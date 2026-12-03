"""Data update coordinator for comma.ai."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, TypedDict

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CommaAPIError, CommaAuthError
from .const import ATHENA_UPDATE_INTERVAL, CONF_IGNORE_NON_OWNED, DOMAIN, UPDATE_INTERVAL

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from . import CommaConfigEntry
    from .api import CommaAPIClient

_LOGGER = logging.getLogger(__name__)


class CommaDevice(TypedDict):
    """Type for comma device data."""

    dongle_id: str
    alias: str
    device_type: str
    is_owner: bool
    is_paired: bool
    prime: bool
    location_lat: float | None
    location_lng: float | None
    location_time: int | None
    last_athena_ping: int | None
    openpilot_version: str | None
    git_branch: str | None
    git_commit: str | None
    git_commit_date: str | None
    git_remote: str | None
    git_dirty: bool | None
    platform: str | None
    stats: dict[str, Any] | None
    car_battery_voltage: float | None
    car_running: bool | None
    panda_state: dict[str, Any] | None
    driving_model: str | None
    requested_upload_status: str | None
    requested_upload_count: int | None
    requested_upload_progress: float | None
    requested_upload_batch_progress: float | None


class AthenaData(TypedDict):
    """Type for live data fetched from the device via athena."""

    car_battery_voltage: float | None
    car_running: bool | None
    panda_state: dict[str, Any] | None
    driving_model: str | None


NO_ATHENA_DATA = AthenaData(
    car_battery_voltage=None, car_running=None, panda_state=None, driving_model=None,
)


def _get_active_model_display_name(model_manager: dict[str, Any] | None) -> str | None:
    """Get the display name of the active driving model from a modelManagerSP message.

    ``modelManagerSP`` is published by sunnypilot and its forks; stock openpilot does
    not send it, in which case no model is reported and this returns None.
    """
    if not model_manager:
        return None
    active_bundle = model_manager.get("activeBundle")
    if not active_bundle:
        return None
    return active_bundle.get("displayName")


def _summarize_requested_uploads(
    uploads: list[dict[str, Any]] | None,
) -> tuple[str | None, int | None, float | None]:
    """Summarize only Athena-requested transfers (not background logger uploads)."""
    if uploads is None:
        return None, None, None
    active = [item for item in uploads if item.get("current") is True]
    progress = [
        float(item["progress"]) for item in active
        if isinstance(item.get("progress"), (int, float))
        and 0 <= item["progress"] <= 1
    ]
    if active:
        status = "uploading"
    elif any(isinstance(item.get("retry_count"), int) and item["retry_count"] > 0 for item in uploads):
        status = "retrying"
    elif uploads:
        status = "queued"
    else:
        status = "idle"
    # Equal-weighted active file progress, not a byte-weighted backlog percentage.
    percent = round(sum(progress) / len(progress) * 100, 1) if progress else None
    return status, len(uploads), percent


class UploadBatch:
    """Track an observed queue until empty; each transfer has equal weight."""

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def update(self, uploads: list[dict[str, Any]] | None) -> float | None:
        """Return observed queue clearance, including partial active progress.

        A disappearance can be completion, cancellation or removal. A new file
        expands the batch; a retry can lower progress. Never infer bytes.
        """
        if uploads is None:
            return None
        if not uploads:
            self.seen.clear()
            return 100.0
        if any(not isinstance(item.get("id"), str) or not item["id"] for item in uploads):
            return None
        current = {item["id"]: item for item in uploads}
        self.seen.update(current)
        cleared = len(self.seen - current.keys())
        partial = sum(
            float(item["progress"])
            for item in current.values()
            if item.get("current") is True
            and isinstance(item.get("progress"), (int, float))
            and 0 <= item["progress"] <= 1
        )
        return round((cleared + partial) / len(self.seen) * 100, 1)


class CommaCoordinatorData(TypedDict):
    """Type for coordinator data."""

    profile: dict[str, Any]
    devices: dict[str, CommaDevice]


class CommaDataUpdateCoordinator(DataUpdateCoordinator[CommaCoordinatorData]):
    """Class to manage fetching comma.ai data."""

    config_entry: CommaConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: CommaConfigEntry, api_client: CommaAPIClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.api_client = api_client
        self._athena_cache: dict[str, AthenaData] = {}
        self._athena_fetched_at = float("-inf")
        self._upload_batches: dict[str, UploadBatch] = {}

    async def _async_update_data(self) -> CommaCoordinatorData:
        """Fetch data from API."""
        try:
            async with asyncio.TaskGroup() as tg:
                profile_task = tg.create_task(self.api_client.get_profile())
                devices_task = tg.create_task(self.api_client.get_devices())

            profile = profile_task.result()
            devices_list = devices_task.result()

            # Filter out non-owned devices if configured
            ignore_non_owned = self.config_entry.data.get(CONF_IGNORE_NON_OWNED, False)
            if ignore_non_owned:
                devices_list = [d for d in devices_list if d.get("is_owner", False)]

            # Convert devices list to dict keyed by dongle_id
            devices: dict[str, CommaDevice] = {}
            
            # Fetch stats, location and recent routes for each device
            stats_tasks = {}
            location_tasks = {}
            # athena goes over the device's own (often metered) connection, so poll it less often
            fetch_athena = time.monotonic() - self._athena_fetched_at >= ATHENA_UPDATE_INTERVAL
            athena_tasks = {}
            upload_tasks = {}
            routes_tasks = {}
            async with asyncio.TaskGroup() as tg:
                for device in devices_list:
                    dongle_id = device["dongle_id"]
                    stats_tasks[dongle_id] = tg.create_task(
                        self._get_device_stats(dongle_id)
                    )
                    location_tasks[dongle_id] = tg.create_task(
                        self._get_device_location(dongle_id)
                    )
                    if fetch_athena:
                        athena_tasks[dongle_id] = tg.create_task(
                            self._get_athena_data(dongle_id)
                        )
                    upload_tasks[dongle_id] = tg.create_task(
                        self._get_requested_uploads(dongle_id)
                    )
                    routes_tasks[dongle_id] = tg.create_task(
                        self._get_device_routes(dongle_id)
                    )
            if fetch_athena:
                self._athena_cache = {d: t.result() for d, t in athena_tasks.items()}
                self._athena_fetched_at = time.monotonic()
            
            self._upload_batches = {
                dongle_id: batch for dongle_id, batch in self._upload_batches.items()
                if dongle_id in upload_tasks
            }
            for device in devices_list:
                dongle_id = device["dongle_id"]
                stats = stats_tasks[dongle_id].result()
                location = location_tasks[dongle_id].result()
                athena = self._athena_cache.get(dongle_id, NO_ATHENA_DATA)
                latest_route = self._latest_route(routes_tasks[dongle_id].result())
                uploads = upload_tasks[dongle_id].result()
                status, count, progress = _summarize_requested_uploads(uploads)
                batch = self._upload_batches.setdefault(dongle_id, UploadBatch())
                batch_progress = batch.update(uploads)
                
                devices[dongle_id] = CommaDevice(
                    dongle_id=dongle_id,
                    alias=device.get("alias", "Unknown"),
                    device_type=device.get("device_type", "unknown"),
                    is_owner=device.get("is_owner", False),
                    is_paired=device.get("is_paired", False),
                    prime=device.get("prime", False),
                    location_lat=location.get("lat") if location else None,
                    location_lng=location.get("lng") if location else None,
                    location_time=location.get("time") if location else None,
                    last_athena_ping=device.get("last_athena_ping"),
                    openpilot_version=device.get("openpilot_version"),
                    git_branch=latest_route.get("git_branch"),
                    git_commit=latest_route.get("git_commit"),
                    git_commit_date=latest_route.get("git_commit_date"),
                    git_remote=latest_route.get("git_remote"),
                    git_dirty=latest_route.get("git_dirty"),
                    platform=latest_route.get("platform"),
                    stats=stats,
                    car_battery_voltage=athena["car_battery_voltage"],
                    car_running=athena["car_running"],
                    panda_state=athena["panda_state"],
                    driving_model=athena["driving_model"],
                    requested_upload_status=status,
                    requested_upload_count=count,
                    requested_upload_progress=progress,
                    requested_upload_batch_progress=batch_progress,
                )

            return CommaCoordinatorData(
                profile=profile,
                devices=devices,
            )

        except Exception as err:
            if isinstance(err, ExceptionGroup):
                if err.subgroup(CommaAuthError):
                    raise ConfigEntryAuthFailed("JWT token is invalid or expired") from err
                err = err.exceptions[0]
            if isinstance(err, CommaAPIError):
                raise UpdateFailed(f"Error communicating with API: {err}") from err
            raise UpdateFailed(f"Unexpected error: {err}") from err

    async def _get_device_stats(self, dongle_id: str) -> dict[str, Any] | None:
        """Get device stats, return None if not available."""
        try:
            return await self.api_client.get_device_stats(dongle_id)
        except CommaAPIError:
            _LOGGER.debug("Could not fetch stats for device %s", dongle_id)
            return None

    async def _get_device_location(self, dongle_id: str) -> dict[str, Any] | None:
        """Get device location, return None if not available."""
        try:
            return await self.api_client.get_device_location(dongle_id)
        except CommaAPIError:
            _LOGGER.debug("Could not fetch location for device %s", dongle_id)
            return None

    async def _get_device_routes(self, dongle_id: str) -> list[dict[str, Any]]:
        """Get recent device routes, return an empty list if not available."""
        try:
            return await self.api_client.get_device_routes(dongle_id)
        except CommaAPIError:
            _LOGGER.debug("Could not fetch routes for device %s", dongle_id)
            return []

    @staticmethod
    def _latest_route(routes: list[dict[str, Any]]) -> dict[str, Any]:
        """Return the most recent route, or an empty dict when there are none."""
        if not routes:
            return {}
        return max(routes, key=lambda route: route.get("create_time") or 0)

    async def _get_athena_data(self, dongle_id: str) -> AthenaData:
        """Get live data from the device, all None if it's offline."""
        try:
            device_state, panda_states = await asyncio.gather(
                self.api_client.get_athena_message(dongle_id, "deviceState"),
                self.api_client.get_athena_message(dongle_id, "pandaStates"),
            )
        except CommaAuthError:
            raise
        except Exception:
            _LOGGER.debug("Could not reach device %s via athena", dongle_id)
            return NO_ATHENA_DATA

        _LOGGER.debug("Athena pandaStates for %s: %s", dongle_id, panda_states)
        return AthenaData(
            car_battery_voltage=panda_states[0]["voltage"] / 1000 if panda_states else None,
            car_running=device_state.get("started") if device_state else None,
            panda_state=panda_states[0] if panda_states else None,
            driving_model=await self._get_driving_model(dongle_id),
        )

    async def _get_requested_uploads(self, dongle_id: str) -> list[dict[str, Any]] | None:
        """Keep unsupported or unavailable upload RPCs isolated from other sensors."""
        try:
            return await self.api_client.get_requested_uploads(dongle_id)
        except Exception:
            _LOGGER.debug("Could not fetch requested uploads for %s", dongle_id)
            return None

    async def _get_driving_model(self, dongle_id: str) -> str | None:
        """Get the active driving model, or None when it is not reported.

        The ``modelManagerSP`` message is large and only published by sunnypilot
        and its forks, so fetch it separately: a timeout here must not blank out
        the other athena sensors.
        """
        try:
            model_manager = await self.api_client.get_athena_message(
                dongle_id, "modelManagerSP"
            )
        except CommaAuthError:
            raise
        except Exception:
            _LOGGER.debug("Could not fetch model manager for %s", dongle_id)
            return None
        return _get_active_model_display_name(model_manager)
