import numpy as np

from app.engine.lock import CooldownGate, LockConfig, PlateLocker, consensus_plate, Vote
from app.engine.ocr import PlateRead
from app.engine.plates_in import parse_plate


def rd(plate, conf=0.95, raw=None, valid=True):
    p = parse_plate(plate)
    return PlateRead(raw or plate, p.plate if valid else "", valid, conf, conf, p)


def locker(**kw):
    t = [0.0]
    cfg = LockConfig(**kw)
    return PlateLocker(cfg, CooldownGate(cfg.cooldown_sec, lambda: t[0])), t


def test_single_frame_never_logs():
    lk, _ = locker()
    assert lk.add(1, rd("TN09AB1234"), None, 0) is None


def test_locks_after_n_consecutive():
    lk, _ = locker(lock_frames=3)
    assert lk.add(1, rd("TN09AB1234"), None, 0) is None
    assert lk.add(1, rd("TN09AB1234"), None, 1) is None
    ev = lk.add(1, rd("TN09AB1234"), None, 2)
    assert ev and ev.plate == "TN09AB1234" and ev.status == "confirmed" and ev.frames >= 3
    assert lk.add(1, rd("TN09AB1234"), None, 3) is None  # closed: no double lock


def test_majority_vote_survives_a_bad_frame():
    lk, _ = locker(lock_frames=3, window=5)
    seq = ["TN09AB1234", "TN09AB1234", "TN09AB1284", "TN09AB1234"]
    evs = [lk.add(1, rd(p), None, i) for i, p in enumerate(seq)]
    assert evs[:3] == [None, None, None]
    assert evs[3] and evs[3].plate == "TN09AB1234"


def test_medium_confidence_goes_to_review_after_patience():
    lk, _ = locker(lock_frames=3, patience=5)
    out = [lk.add(1, rd("TN09AB1234", 0.7), None, i) for i in range(5)]
    assert all(o is None for o in out[:4])
    assert out[4].status == "needs_review"


def test_low_confidence_discarded():
    lk, _ = locker(lock_frames=3, patience=4)
    out = [lk.add(1, rd("TN09AB1234", 0.3), None, i) for i in range(6)]
    assert all(o is None for o in out)
    assert lk.finalize(1) is None


def test_unlocked_track_end_goes_to_review():
    lk, _ = locker()
    lk.add(1, rd("TN09AB1234", 0.7), None, 0)
    ev = lk.finalize(1)
    assert ev and ev.status == "needs_review" and ev.reason == "track_ended"


def test_invalid_read_saved_for_review_with_raw_text():
    lk, _ = locker()
    lk.add(1, PlateRead("T?9AB12", "", False, 0.3, 0.6, parse_plate("")), np.zeros((4, 4, 3), np.uint8), 0)
    ev = lk.finalize(1)
    assert ev and ev.plate == "" and ev.raw_text == "T?9AB12" and ev.status == "needs_review"


def test_cooldown_suppresses_repeat_then_allows_after_window():
    lk, t = locker(cooldown_sec=60)
    for tid in (1, 2):
        for i in range(3):
            ev = lk.add(tid, rd("TN09AB1234"), None, i, now=t[0])
        assert ev is not None
        if tid == 1:
            assert not ev.suppressed
        else:
            assert ev.suppressed
    t[0] = 100
    for i in range(3):
        ev = lk.add(3, rd("TN09AB1234"), None, i, now=t[0])
    assert ev and not ev.suppressed


def test_consensus_repairs_flipped_character():
    votes = [Vote(p, 0.9, p, None, i) for i, p in enumerate(
        ["TN09AB1234", "TN09AB1284", "TN09AB1234", "TN09AB1734"])]
    plate, conf, n = consensus_plate(votes)
    assert plate == "TN09AB1234" and n >= 2
