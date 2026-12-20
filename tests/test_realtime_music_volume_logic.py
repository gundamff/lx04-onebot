"""Executable tests mirroring RealtimeMusicVolumeLogic (keep in sync with Java)."""

from __future__ import annotations


def clamp_target(target: int, min_target: int, max_target: int) -> int:
    if max_target < min_target:
        return target
    return max(min_target, min(max_target, target))


def apply_relative_hw_change_to_target(
    current_target: int, hw_old: int, hw_new: int, min_target: int, max_target: int
) -> int:
    if current_target <= 0:
        return current_target
    delta = hw_new - hw_old
    return clamp_target(current_target + delta, min_target, max_target)


def apply_direction_delta_to_target(
    current_target: int, direction: int, min_target: int, max_target: int
) -> int:
    if current_target <= 0 or direction == 0:
        return current_target
    delta = 1 if direction > 0 else -1
    return clamp_target(current_target + delta, min_target, max_target)


def should_ignore_volume_broadcast_after_provider_adjust(
    now_uptime_ms: int, last_provider_adjust_uptime_ms: int, coalesce_window_ms: int
) -> bool:
    if last_provider_adjust_uptime_ms <= 0 or coalesce_window_ms <= 0:
        return False
    age = now_uptime_ms - last_provider_adjust_uptime_ms
    return 0 <= age <= coalesce_window_ms


def should_ignore_volume_broadcast_as_self_write(
    hw_old: int,
    hw_new: int,
    pending_old: int,
    pending_new: int,
    now_uptime_ms: int,
    pending_until_uptime_ms: int,
) -> bool:
    if pending_until_uptime_ms <= 0 or now_uptime_ms > pending_until_uptime_ms:
        return False
    if pending_old < 0 or pending_new < 0:
        return False
    return hw_old == pending_old and hw_new == pending_new


def restore_index_for_end_of_session(baseline: int, user_target: int) -> int:
    if user_target > 0:
        return user_target
    return baseline


def test_baseline_16_volume_up_hw_1_to_2_target_17() -> None:
    assert apply_relative_hw_change_to_target(16, 1, 2, 1, 20) == 17


def test_consecutive_volume_up_increments_target() -> None:
    t = 16
    t = apply_relative_hw_change_to_target(t, 1, 2, 1, 20)
    assert t == 17
    t = apply_relative_hw_change_to_target(t, 1, 2, 1, 20)
    assert t == 18
    t = apply_relative_hw_change_to_target(t, 1, 2, 1, 20)
    assert t == 19


def test_volume_down_decrements_target() -> None:
    t = apply_relative_hw_change_to_target(16, 2, 1, 1, 20)
    assert t == 15


def test_volume_down_at_hw_floor_via_direction_decrements_target() -> None:
    assert apply_direction_delta_to_target(16, -1, 1, 20) == 15


def test_consecutive_volume_down_at_floor_via_direction() -> None:
    t = 16
    for expected in (15, 14, 13):
        t = apply_direction_delta_to_target(t, -1, 1, 20)
        assert t == expected


def test_volume_down_at_min_target_stays_at_one() -> None:
    assert apply_direction_delta_to_target(1, -1, 1, 20) == 1
    t = 2
    t = apply_direction_delta_to_target(t, -1, 1, 20)
    assert t == 1
    assert apply_direction_delta_to_target(t, -1, 1, 20) == 1


def test_volume_up_then_down_via_direction() -> None:
    t = apply_direction_delta_to_target(16, 1, 1, 20)
    assert t == 17
    t = apply_direction_delta_to_target(t, -1, 1, 20)
    assert t == 16


def test_provider_then_broadcast_not_double_counted() -> None:
    provider_at = 5_000
    window = 800
    assert should_ignore_volume_broadcast_after_provider_adjust(5_200, provider_at, window)
    t = 16
    if not should_ignore_volume_broadcast_after_provider_adjust(5_200, provider_at, window):
        t = apply_relative_hw_change_to_target(t, 1, 2, 1, 20)
    assert t == 16
    assert not should_ignore_volume_broadcast_after_provider_adjust(6_000, provider_at, window)
    t = apply_relative_hw_change_to_target(t, 1, 2, 1, 20)
    assert t == 17


def test_self_reclamp_broadcast_does_not_change_target_via_ignore() -> None:
    pending_until = 10_000
    assert should_ignore_volume_broadcast_as_self_write(2, 1, 2, 1, 5_000, pending_until)
    # Target would only change if we applied hw delta; caller must skip when ignore is true.
    target = 17
    if not should_ignore_volume_broadcast_as_self_write(2, 1, 2, 1, 5_000, pending_until):
        target = apply_relative_hw_change_to_target(target, 2, 1, 1, 20)
    assert target == 17


def test_user_volume_down_same_shape_not_ignored_without_pending() -> None:
    assert not should_ignore_volume_broadcast_as_self_write(2, 1, -1, -1, 5_000, 0)


def test_user_volume_down_same_shape_not_ignored_after_window() -> None:
    assert not should_ignore_volume_broadcast_as_self_write(2, 1, 2, 1, 15_000, 10_000)


def test_no_keypress_end_restore_baseline_16() -> None:
    assert restore_index_for_end_of_session(16, 16) == 16
    assert restore_index_for_end_of_session(16, -1) == 16


def test_end_restore_after_volume_up() -> None:
    target = apply_relative_hw_change_to_target(16, 1, 2, 1, 20)
    assert restore_index_for_end_of_session(16, target) == 17


def test_java_source_wires_logic_class() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    gate = (
        root
        / "device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/LocalAudioGate.java"
    ).read_text(encoding="utf-8")
    assert "RealtimeMusicVolumeLogic.applyRelativeHwChangeToTarget" in gate
    assert "RealtimeMusicVolumeLogic.shouldIgnoreVolumeBroadcastAsSelfWrite" in gate
    assert "RealtimeVolumeKeySession" in gate
    assert "handleRealtimeVolumeKeyDirection" in gate
    assert "RealtimeMusicVolumeLogic.applyDirectionDeltaToTarget" in gate