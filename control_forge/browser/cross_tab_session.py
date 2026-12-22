"""Browser-level cross-tab capture session & CDP Target watcher.

Shifts capture orchestration from a single-page listener to a browser-level
Target lifecycle coordinator: when a tracked page opens a popup/new tab
(via target="_blank" or window.open), capture & JEV state automatically follow
the new tab and return to the opener tab when the popup closes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import threading
from typing import Callable
import urllib.parse
import uuid

from control_forge.browser.cdp_client import CDPClient


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_ordinary_http_url(url: str | None) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


class CrossTabSession:
    """Pure, deterministic state machine for browser-level cross-tab recording."""

    def __init__(self, root_target_id: str, root_url: str = "", root_title: str = "",
                 *, jev_capture: bool = False):
        self.session_id = f"xtab-{uuid.uuid4().hex[:16]}"
        self.created_at = _utc_now()
        self.root_target_id = root_target_id
        self.active_target_id = root_target_id
        self.jev_capture = bool(jev_capture)
        self._lock = threading.RLock()
        self.tracked_targets: dict[str, dict] = {
            root_target_id: {
                "targetId": root_target_id,
                "url": root_url,
                "title": root_title,
                "startTitle": root_title,
                "openerId": None,
                "alive": True,
                "pendingNavigation": False,
                "attached": True,
            }
        }
        self.events: list[dict] = [{
            "ts": self.created_at,
            "type": "session-started",
            "targetId": root_target_id,
            "url": root_url,
        }]

    def set_jev_capture(self, enabled: bool) -> None:
        with self._lock:
            self.jev_capture = bool(enabled)

    def on_browser_event(self, event: dict) -> dict | None:
        method = event["method"]
        params = event.get("params") or {}
        if method == "Target.targetCreated":
            return self.on_target_created(params.get("targetInfo"))
        if method == "Target.targetInfoChanged":
            return self.on_target_info_changed(params.get("targetInfo"))
        if method == "Target.targetDestroyed":
            return self.on_target_destroyed(params.get("targetId"))
        return None

    def on_target_created(self, target_info: dict) -> dict | None:
        """Handle CDP Target.targetCreated. Returns follow action if a tracked tab opened a popup."""
        if not isinstance(target_info, dict) or target_info.get("type") != "page":
            return None
        target_id = target_info.get("targetId")
        opener_id = target_info.get("openerId")
        if not isinstance(target_id, str) or not target_id or not isinstance(opener_id, str):
            return None
        with self._lock:
            opener = self.tracked_targets.get(opener_id)
            if not opener or not opener["alive"] or target_id in self.tracked_targets:
                return None
            url = str(target_info.get("url") or "")
            title = str(target_info.get("title") or "")
            ready = is_ordinary_http_url(url)
            self.tracked_targets[target_id] = {
                "targetId": target_id,
                "url": url,
                "title": title,
                "openerId": opener_id,
                "alive": True,
                "pendingNavigation": not ready,
                "attached": False,
            }
            if not ready:
                return None
            return self._emit_follow(opener_id, target_id, url, title, reason="popup-opened")

    def on_target_info_changed(self, target_info: dict) -> dict | None:
        """Handle CDP Target.targetInfoChanged. Follows once a pending popup finishes navigating."""
        if not isinstance(target_info, dict) or target_info.get("type") != "page":
            return None
        target_id = target_info.get("targetId")
        if not isinstance(target_id, str):
            return None
        with self._lock:
            entry = self.tracked_targets.get(target_id)
            if not entry or not entry["alive"]:
                return None
            url = str(target_info.get("url") or "")
            title = str(target_info.get("title") or "")
            old_url = entry["url"]
            entry["url"] = url
            entry["title"] = title
            if entry["pendingNavigation"] and is_ordinary_http_url(url):
                entry["pendingNavigation"] = False
                return self._emit_follow(entry["openerId"], target_id, url, title, reason="popup-opened")
            if old_url != url and is_ordinary_http_url(url):
                self.events.append({
                    "ts": _utc_now(),
                    "type": "tab-navigated",
                    "targetId": target_id,
                    "fromUrl": old_url,
                    "toUrl": url,
                })
            return None

    def on_target_destroyed(self, target_id: str) -> dict | None:
        """Handle CDP Target.targetDestroyed. Returns fallback action to parent tab if active popup closed."""
        if not isinstance(target_id, str):
            return None
        with self._lock:
            entry = self.tracked_targets.get(target_id)
            if not entry or not entry["alive"]:
                return None
            entry["alive"] = False
            entry["attached"] = False
            self.events.append({
                "ts": _utc_now(),
                "type": "tab-closed",
                "targetId": target_id,
                "url": entry["url"],
            })
            if target_id != self.active_target_id:
                return None
            # Walk up the opener chain to find the nearest alive parent tab.
            candidate = entry.get("openerId")
            while candidate and candidate in self.tracked_targets:
                parent = self.tracked_targets[candidate]
                if parent["alive"]:
                    return self._emit_follow(target_id, candidate, parent["url"], parent["title"],
                                             reason="popup-closed-return")
                candidate = parent.get("openerId")
            return None

    def record_navigation(self, target_id, url):
        with self._lock:
            target = self.tracked_targets.get(target_id)
            if target:
                self.on_target_info_changed({'type':'page','targetId':target_id,'title':target['title'],'url':url})

    def observe_tab(self, target_id, url, title="", opener_id=None):
        """Admit an actual foreground tab or trusted gesture, including independent tabs."""
        if not is_ordinary_http_url(url):
            return
        with self._lock:
            entry = self.tracked_targets.get(target_id)
            if entry is None:
                self.tracked_targets[target_id] = {
                    "targetId":target_id, "url":url, "title":title, "openerId":opener_id,
                    "alive":True, "pendingNavigation":False, "attached":False,
                }
            else:
                self.on_target_info_changed({"type":"page", "targetId":target_id, "url":url, "title":title})
            if target_id != self.active_target_id:
                reason = "popup-opened" if opener_id == self.active_target_id else "foreground-tab"
                self._emit_follow(self.active_target_id,target_id,url,title,reason=reason)

    def close_observed_tab(self, target_id):
        """The next real foreground event determines the next active tab."""
        with self._lock:
            entry = self.tracked_targets.get(target_id)
            if not entry or not entry["alive"]:
                return
            entry["alive"] = entry["attached"] = False
            self.events.append({"ts":_utc_now(),"type":"tab-closed","targetId":target_id,"url":entry["url"]})

    def record_capture(self, target_id: str, capture_id: str, *, jev_kind: str | None = None,
                       trigger: str | None = None, occurred_at=None, url=None) -> None:
        with self._lock:
            when = _utc_now()
            try:
                parsed = datetime.fromisoformat(occurred_at)
                if parsed.tzinfo and datetime.fromisoformat(self.created_at) <= parsed <= datetime.fromisoformat(when):
                    when = parsed.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
            self.events.append({
                "ts": when,
                "type": "capture-recorded",
                "targetId": target_id,
                "captureId": capture_id,
                **({"url":url} if url else {}),
                **({"jevKind": jev_kind} if jev_kind else {}),
                **({"trigger": trigger} if trigger else {}),
            })

    def _emit_follow(self, from_id: str | None, to_id: str, url: str, title: str, *, reason: str) -> dict:
        if self.active_target_id in self.tracked_targets:
            self.tracked_targets[self.active_target_id]["attached"] = False
        self.active_target_id = to_id
        self.tracked_targets[to_id]["attached"] = True
        transition = {
            "ts": _utc_now(),
            "type": "tab-transition",
            "reason": reason,
            "fromTargetId": from_id,
            "toTargetId": to_id,
            "url": url,
            "title": title,
            "preserveJevCapture": self.jev_capture,
        }
        self.events.append(transition)
        return {
            "action": "attach",
            "sessionId": self.session_id,
            "reason": reason,
            "fromTargetId": from_id,
            "toTargetId": to_id,
            "url": url,
            "title": title,
            "preserveJevCapture": self.jev_capture,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "schemaVersion": 1,
                "sessionId": self.session_id,
                "createdAt": self.created_at,
                "rootTargetId": self.root_target_id,
                "activeTargetId": self.active_target_id,
                "jevCapture": self.jev_capture,
                "tabs": [dict(v) for v in self.tracked_targets.values()],
                "events": sorted((dict(event) for event in self.events), key=lambda event:event['ts']),
            }


class BrowserTargetWatcher:
    """Forward browser target lifecycle events to the desktop event queue."""

    def __init__(self, endpoint: str, on_event: Callable[[dict], None]):
        def forward(event):
            if event.get("method") in {"Target.targetCreated", "Target.targetInfoChanged", "Target.targetDestroyed"}:
                on_event(event)

        self._client = CDPClient(endpoint, forward)
        self._client.http_timeout = 3.0

    def start(self) -> None:
        try:
            self._client.connect_browser()
            self._client.call("Target.setDiscoverTargets", {"discover": True}, timeout=3.0)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._client.close()
