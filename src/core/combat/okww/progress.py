"""Encounter counters and recovery for repeated fallback attacks."""
from collections import Counter, defaultdict
import logging
import time

logger = logging.getLogger(__name__)


class CombatStats:
    def __init__(self):
        self.team = Counter()
        self.characters = defaultdict(Counter)
        self.active = None
        self.since = None
        self.lost = None

    def enter(self, char):
        name = f"{char.index + 1}-{type(char).__name__}"
        if name != self.active:
            self.leave()
            self.active = name
            self.since = time.monotonic()
            self.characters[name]["entries"] += 1
            self.last_attack = None
            self.skill_seen = False

    def leave(self):
        if self.active is not None:
            self.characters[self.active]["seconds"] += time.monotonic() - self.since
            self.active = None

    def attack(self):
        if self.active is None:
            return
        now = time.monotonic()
        if self.last_attack is None or now - self.last_attack > 0.45:
            self.attack_start = now
        self.last_attack = now
        row = self.characters[self.active]
        row["longest_basic"] = max(row["longest_basic"], now - self.attack_start)

    def event(self, name):
        if self.active is not None:
            self.last_attack = None
            if name in ("E", "Q", "R", "H1", "H2"):
                self.skill_seen = True
            if name == "switch" and not self.skill_seen:
                self.characters[self.active]["no_skill"] += 1
            self.characters[self.active][name] += 1

    def lock(self, now, locked):
        if not locked and self.lost is None:
            self.lost = now
            self.team["losses"] += 1
        elif locked and self.lost is not None:
            self.team["recovered"] += 1
            self.team["recovery_seconds"] += round(now - self.lost, 2)
            self.lost = None

    def report(self, reason):
        self.leave()
        self.lost = None
        logger.info("OKWW encounter cumulative reason=%s team=%s", reason, dict(self.team))
        for name, row in self.characters.items():
            logger.info("OKWW summary %s entries=%d field=%.1fs E=%d Q=%d R=%d R_missed=%d "
                        "R_timeout=%d R_recovered=%d H1=%d H2=%d longest_basic=%.1fs stalls=%d "
                        "fallback=%d switch_requests=%d no_recorded_skill=%d",
                        name, row["entries"], row["seconds"], row["E"], row["Q"], row["R"],
                        row["R_missed"], row["R_unknown"], row["R_recovered"], row["H1"], row["H2"],
                        row["longest_basic"], row["stalls"],
                        row["fallback"], row["switch_requests"], row["no_skill"])


class AttackProgress:
    """Called only at safe, unscripted normal-attack decisions."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.last = None
        self.baseline = None
        self.stage = 0

    def sample(self, task, char, stats):
        now = time.monotonic()
        if task.combat_check_suspended or task.charging or task.warming_up:
            self.reset()
            return None
        if self.last is None or now - self.last > 0.45:
            self.reset()
            self.next_check = now
        self.last = now
        if now < self.next_check:
            return None
        self.next_check = now + 0.35
        if task.in_team()[:2] != (True, char.index) or task.target_state() is not True:
            self.reset()
            return None
        con = task.get_current_con()
        full = char.is_forte_full()
        if self.baseline is None or abs(con - self.baseline) >= 0.04 or full != self.full or (con == 1) != (self.baseline == 1):
            self.baseline, self.full = con, full
            self.since, self.stage = now, 0
        elapsed = now - self.since
        if elapsed < 2 or full:
            return None
        if self.stage == 0:
            self.stage = 1
            stats.event("stalls")
            logger.info("OKWW %s basic attacks unchanged %.1fs con=%.2f forte=%s",
                        char, elapsed, con, full)
        if elapsed >= 3 and self.stage == 1:
            self.stage = 2
            if char.echo_available():
                stats.event("fallback")
                return "echo"
        if (elapsed >= 5 and con == self.baseline == 1
                and any(c and c is not char and task.is_slot_alive(c.index) for c in task.chars)):
            # Only yield with an outro. Never interrupt a hold or a scripted combo.
            stats.event("switch_requests")
            self.reset()
            return "switch"
        return None
