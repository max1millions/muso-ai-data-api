#!/usr/bin/env python3
"""
Request tracking module for MUSO.ai API usage.

Local JSON files pace per-minute throughput (Start tier: 300 req/min).
Billed spend is recorded in the rightstune schema when db_request_tracker
is importable (parent MUSO-API repo).
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Tuple


def _current_minute() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M")


def _record_to_rightstune_db(
    count: int = 1,
    headers: Mapping[str, Any] | None = None,
    billed: bool = True,
) -> None:
    """Best-effort write to muso_api_usage. Never raises."""
    try:
        parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if parent not in sys.path:
            sys.path.insert(0, parent)
        from db_request_tracker import record_muso_rate_limited, record_muso_request

        if billed:
            record_muso_request(count, headers=headers)
        else:
            record_muso_rate_limited(count, headers=headers)
    except Exception:
        pass


class RequestTracker:
    def __init__(self, config_file: str = "api_config.json"):
        """
        Initialize the request tracker.

        Args:
            config_file (str): Path to configuration file
        """
        script_dir = os.path.dirname(os.path.abspath(__file__))

        self.tracking_dir = os.path.join(script_dir, "tracking_data")
        os.makedirs(self.tracking_dir, exist_ok=True)

        self.config_file = os.path.join(self.tracking_dir, config_file)
        self.data_file = os.path.join(self.tracking_dir, "api_usage.json")

        self.config = self._load_config()
        self.usage_data = self._load_usage_data()

    def _rate_limit_per_min(self) -> int:
        if "rate_limit_per_min" in self.config:
            return int(self.config.get("rate_limit_per_min") or 300)
        return int(self.config.get("daily_limit") or 300)

    def _load_config(self) -> Dict[str, Any]:
        """Load configuration settings."""
        default_config = {
            "enabled": True,
            "rate_limit_per_min": 300,
            "rate_limit_rps": 5,
            "warning_thresholds": [80, 90, 95],
            "enforce_limit": True,
        }

        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r") as f:
                    loaded_config = json.load(f)
                    default_config.update(loaded_config)
            except (json.JSONDecodeError, IOError) as e:
                print(f"Warning: Could not load config file {self.config_file}: {e}")
                print("Using default configuration.")
        else:
            self._save_config(default_config)
            print(f"Created new API tracking configuration at: {self.config_file}")

        return default_config

    def _save_config(self, config: Dict[str, Any]) -> None:
        """Save configuration to file."""
        try:
            with open(self.config_file, "w") as f:
                json.dump(config, f, indent=2)
        except IOError as e:
            print(f"Warning: Could not save config file: {e}")

    def _load_usage_data(self) -> Dict[str, Any]:
        """Load usage data from file."""
        default_data = {
            "minute": _current_minute(),
            "requests_made": 0,
            "last_reset": str(datetime.now()),
        }

        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r") as f:
                    data = json.load(f)

                if data.get("minute") != _current_minute():
                    data = default_data
                    self._save_usage_data(data)

                return data
            except (json.JSONDecodeError, IOError) as e:
                print(f"Warning: Could not load usage data: {e}")

        self._save_usage_data(default_data)
        print(f"Created new API usage tracking file at: {self.data_file}")
        return default_data

    def _save_usage_data(self, data: Dict[str, Any]) -> None:
        """Save usage data to file."""
        try:
            with open(self.data_file, "w") as f:
                json.dump(data, f, indent=2)
        except IOError as e:
            print(f"Warning: Could not save usage data: {e}")

    def is_enabled(self) -> bool:
        """Check if request tracking is enabled."""
        return self.config.get("enabled", True)

    def get_status(self) -> Dict[str, Any]:
        """Get current per-minute usage status."""
        if not self.is_enabled():
            return {
                "enabled": False,
                "message": "Request tracking is disabled",
            }

        if self.usage_data.get("minute") != _current_minute():
            self.usage_data = {
                "minute": _current_minute(),
                "requests_made": 0,
                "last_reset": str(datetime.now()),
            }
            self._save_usage_data(self.usage_data)

        requests_made = self.usage_data.get("requests_made", 0)
        limit = self._rate_limit_per_min()
        remaining = max(0, limit - requests_made)
        percentage_used = (requests_made / limit) * 100 if limit > 0 else 0

        return {
            "enabled": True,
            "requests_made": requests_made,
            "rate_limit_per_min": limit,
            "daily_limit": limit,
            "remaining": remaining,
            "percentage_used": percentage_used,
            "minute": self.usage_data.get("minute"),
            "date": self.usage_data.get("minute"),
            "last_reset": self.usage_data.get("last_reset"),
        }

    def can_make_request(self, count: int = 1) -> Tuple[bool, str]:
        """
        Check if we can make the specified number of requests this minute.

        Args:
            count (int): Number of requests to check for

        Returns:
            Tuple[bool, str]: (can_make_request, message)
        """
        if not self.is_enabled():
            return True, "Request tracking disabled"

        status = self.get_status()

        if status["remaining"] >= count:
            return True, f"OK - {status['remaining']} requests remaining this minute"
        if self.config.get("enforce_limit", True):
            return False, (
                f"LIMIT EXCEEDED - Only {status['remaining']} requests remaining "
                f"of {status['rate_limit_per_min']}/min"
            )
        return True, (
            f"WARNING - Only {status['remaining']} requests remaining this minute "
            "(limit enforcement disabled)"
        )

    def record_request(
        self,
        count: int = 1,
        endpoint: str = "unknown",
        headers: Mapping[str, Any] | None = None,
    ) -> bool:
        """
        Record that billed requests have been made.

        Args:
            count (int): Number of requests made
            endpoint (str): API endpoint for logging purposes
            headers: Optional Muso response headers for remaining per-minute budget

        Returns:
            bool: True if recorded successfully
        """
        _record_to_rightstune_db(count, headers=headers, billed=True)

        if not self.is_enabled():
            return True

        can_make, message = self.can_make_request(count)

        if not can_make and self.config.get("enforce_limit", True):
            raise Exception(f"Request limit exceeded: {message}")

        self.usage_data["requests_made"] = self.usage_data.get("requests_made", 0) + count
        self.usage_data["last_request"] = str(datetime.now())
        self.usage_data["last_endpoint"] = endpoint
        self.usage_data["minute"] = _current_minute()

        self._save_usage_data(self.usage_data)
        self._check_warnings()

        return True

    def record_rate_limited(
        self,
        count: int = 1,
        headers: Mapping[str, Any] | None = None,
    ) -> bool:
        """Record a 429 without counting it against billed spend."""
        _record_to_rightstune_db(count, headers=headers, billed=False)
        return True

    def _check_warnings(self) -> None:
        """Check if we should issue warnings about usage."""
        status = self.get_status()
        percentage = status["percentage_used"]

        for threshold in self.config.get("warning_thresholds", []):
            if percentage >= threshold:
                remaining = status["remaining"]
                if threshold == max(self.config.get("warning_thresholds", [])):
                    print(
                        f"CRITICAL: {percentage:.1f}% of per-minute API limit used! "
                        f"Only {remaining} requests remaining this minute!"
                    )
                elif percentage >= 90:
                    print(
                        f"WARNING: {percentage:.1f}% of per-minute API limit used. "
                        f"{remaining} requests remaining this minute."
                    )
                elif percentage >= 80:
                    print(
                        f"INFO: {percentage:.1f}% of per-minute API limit used. "
                        f"{remaining} requests remaining this minute."
                    )
                break

    def print_status(self) -> None:
        """Print current usage status."""
        status = self.get_status()

        if not status["enabled"]:
            print("API Request Tracking: DISABLED")
            print(f"   Tracking files location: {self.tracking_dir}")
            return

        print("API Request Usage Status:")
        print(f"   Minute: {status['minute']}")
        print(f"   Requests made: {status['requests_made']}")
        print(f"   Per-minute limit: {status['rate_limit_per_min']}")
        print(f"   Remaining this minute: {status['remaining']}")
        print(f"   Usage: {status['percentage_used']:.1f}%")
        print(f"   Tracking files: {self.tracking_dir}")

        if status["remaining"] <= 0:
            print("   Status: LIMIT REACHED")
        elif status["percentage_used"] >= 95:
            print("   Status: CRITICAL")
        elif status["percentage_used"] >= 90:
            print("   Status: WARNING")
        elif status["percentage_used"] >= 80:
            print("   Status: CAUTION")
        else:
            print("   Status: OK")

    def get_tracking_info(self) -> Dict[str, str]:
        """Get information about tracking file locations."""
        return {
            "tracking_directory": self.tracking_dir,
            "config_file": self.config_file,
            "usage_file": self.data_file,
        }


_tracker = None


def get_tracker() -> RequestTracker:
    """Get the global request tracker instance."""
    global _tracker
    if _tracker is None:
        _tracker = RequestTracker()
    return _tracker


def record_api_request(
    count: int = 1,
    endpoint: str = "unknown",
    headers: Mapping[str, Any] | None = None,
) -> bool:
    """Convenience function to record billed API requests."""
    return get_tracker().record_request(count, endpoint, headers=headers)


def record_api_rate_limited(
    count: int = 1,
    headers: Mapping[str, Any] | None = None,
) -> bool:
    """Convenience function to record a 429 without billed spend."""
    return get_tracker().record_rate_limited(count, headers=headers)


def can_make_api_request(count: int = 1) -> Tuple[bool, str]:
    """Convenience function to check if requests can be made this minute."""
    return get_tracker().can_make_request(count)


def print_api_status() -> None:
    """Convenience function to print API usage status."""
    get_tracker().print_status()


def disable_tracking() -> None:
    """Disable local JSON request tracking (DB spend tracking still runs)."""
    tracker = get_tracker()
    tracker.config["enabled"] = False
    tracker._save_config(tracker.config)
    print("Request tracking disabled")


def enable_tracking(rate_limit_per_min: int = 300, daily_limit: Optional[int] = None) -> None:
    """Enable request tracking with a per-minute limit (daily_limit kept as alias)."""
    tracker = get_tracker()
    tracker.config["enabled"] = True
    limit = int(daily_limit) if daily_limit is not None else int(rate_limit_per_min)
    tracker.config["rate_limit_per_min"] = limit
    tracker._save_config(tracker.config)
    print(f"Request tracking enabled with {limit} requests/min limit")
