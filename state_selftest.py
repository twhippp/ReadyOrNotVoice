"""Self-test for the state-aware executor using a small fake Ready or Not menu.

No game, no window focus and no real key presses are used. The fake game shows
the same command page names the real game exposes, and changes page or closes
when the executor presses the right key. This verifies that:
  * commands are refused (and the menu closed) when the shown menu lacks them,
  * the option key is picked from the shown page (locked / trapped variants),
  * successful command sequences match the real menus.
"""
from __future__ import annotations

import contextlib
import copy
import io

PAGES = {
    "door": ["StackUp", "None", "None", "None", "DeployMirrorgun", "DeployDoorJam", "Cover", "OpenDoor"],
    "trapped": ["StackUp", "None", "None", "None", "DeployMirrorgun", "DisarmTrap", "DeployDoorJam", "Cover", "OpenDoor"],
    "locked": ["None", "PickLock", "None", "None", "DeployMirrorgun", "DeployDoorJam", "Cover", "OpenDoor"],
    "ground_break": ["MoveTo", "None", "Cover", "Hold", "None", "SearchAndSecureRoom"],
    "doorway": ["StackUp", "None", "None", "None", "Cover"],
    "ground": ["MoveTo", "None", "Cover", "Hold", "None", "SearchAndSecureRoom"],
    "npc": ["DoArrestTarget", "None", "None", "TurnAround_Individual", "MoveTo_Exit_Individual"],
    "officer": ["None", "None", "None", "SearchAndSecureRoom_Individual"],
    "officer_shield": ["None", "None", "None", "SearchAndSecureRoom_Individual", "DeployShield"],
    "open_sub": ["Clear", "OpenClearFlashbang", "OpenClearStinger", "OpenClearCSGas",
                 "OpenClear9Bang", "OpenClearLauncher", "OpenClearLeader"],
    "stack_sub": ["StackUpSplit", "StackUpLeft", "StackUpRight", "StackUp"],
    "fall_sub": ["FallIn_Snake", "FallIn_HalfSnake", "FallIn_Diamond", "FallIn_Flock"],
    "breach_sub": ["None", "None", "None", "None", "None"],
    "scan_sub": ["Slide", "Slice", "Snap"],
    "deploy_ground": ["DeployFlashbang", "DeployStinger", "DeployCSGas", "Deploy9Bang",
                      "DeployChemlight", "DeployShield"],
    "npc_move": ["MoveTo_Individual", "MoveTo_MyPosition_Individual", "MoveTo_Stop_Individual"],
    "npc_deploy": ["Taser", "PepperSpray", "PepperBall", "Beanbag", "Melee"],
    "officer_move": ["MoveTo_Individual", "MoveToAndBack_Individual"],
    "officer_focus": ["Focus_Individual", "Focus_MyPosition_Individual", "FocusDoor_Individual",
                      "FocusTarget_Individual", "UnFocus_Individual"],
    "officer_swap": ["SwapWithAlpha1", "SwapWithBeta1", "SwapWithCharlie1", "SwapWithDelta1"],
}

STATE_NAMES = {
    "door": "DoorCommandMenu",
    "trapped": "TrappedDoorCommandMenu",
    "locked": "DoorCommandMenu",
    "doorway": "DoorwayCommandMenu",
    "ground": "GroundCommandMenu",
    "ground_break": "GroundCommandMenu",
    "npc": "CivilianSuspectCommandMenu",
    "officer": "IndividualSwatCommandMenu",
    "officer_shield": "IndividualSwatCommandMenu",
    "open_sub": "DoorOpenSubmenu",
    "stack_sub": "SharedFormationSubmenu",
    "fall_sub": "SharedFormationSubmenu",
    "breach_sub": "SharedBreachLikeSubmenu",
    "scan_sub": "DoorScanSubmenu",
    "deploy_ground": "GroundDeploySubmenu",
    "npc_move": "CivilianSuspectMoveSubmenu",
    "npc_deploy": None,
    "officer_move": "IndividualSwatMoveSubmenu",
    "officer_focus": "IndividualSwatFocusSubmenu",
    "officer_swap": "IndividualSwatSwapWithSubmenu",
}

TRANSITIONS = {
    "door": {"1": "stack_sub", "2": "open_sub", "3": "breach_sub", "4": "scan_sub",
             "5": None, "6": None, "7": None, "8": None},
    "trapped": {"1": "stack_sub", "2": "open_sub", "3": "breach_sub", "4": "scan_sub",
                "5": None, "6": None, "7": None, "8": None, "9": None},
    "locked": {"1": "stack_sub", "2": None, "3": "breach_sub", "4": "scan_sub",
               "6": None, "7": None, "8": None},
    "doorway": {"1": "stack_sub", "2": "open_sub", "4": "scan_sub", "5": None},
    "ground": {"1": None, "2": "fall_sub", "3": None, "4": None, "5": "deploy_ground", "6": None},
    "ground_break": {"1": None, "2": None, "3": None, "4": None, "5": "deploy_ground", "6": None},
    "open_sub": {str(i): None for i in range(1, 8)},
    "stack_sub": {str(i): None for i in range(1, 5)},
    "fall_sub": {str(i): None for i in range(1, 5)},
    "breach_sub": {str(i): "open_sub" for i in range(1, 6)},
    "scan_sub": {str(i): None for i in range(1, 4)},
    "deploy_ground": {str(i): None for i in range(1, 7)},
    "npc": {"1": None, "2": "npc_move", "3": "npc_deploy", "4": None, "5": None},
    "npc_move": {str(i): None for i in range(1, 4)},
    "npc_deploy": {str(i): None for i in range(1, 6)},
    "officer": {"1": "officer_move", "2": "officer_focus", "3": "officer_swap", "4": None},
    "officer_shield": {"1": "officer_move", "2": "officer_focus", "3": "officer_swap", "4": None, "5": None},
    "officer_move": {"1": None, "2": None},
    "officer_focus": {str(i): None for i in range(1, 6)},
    "officer_swap": {str(i): None for i in range(1, 5)},
}


class Snapshot:
    """Same fields as game_state.Snapshot (kept separate to avoid importing ctypes)."""
    def __init__(self, available=True, state=None, is_open=None, commands=None, detail=""):
        self.available = available
        self.state = state
        self.is_open = is_open
        self.commands = list(commands or [])
        self.detail = detail


class FakeGame:
    def __init__(self, target: str):
        self.target = target
        self.open = False
        self.page = None
        self.state = "GameplayNoMenu"
        self.commands: list[str] = []
        self.pressed: list[str] = []

    def press(self, key) -> None:
        key = str(key)
        self.pressed.append(key)
        if key == "mouse3":
            if self.open:
                self._close()
            else:
                self.open = True
                self.page = self.target
                self.state = STATE_NAMES[self.target]
                self.commands = list(PAGES[self.target])
            return
        if not self.open or not key.isdigit():
            return
        nxt = TRANSITIONS[self.page].get(key)
        if nxt is None:
            self._close()
        else:
            self.page = nxt
            self.state = STATE_NAMES[nxt]
            self.commands = list(PAGES[nxt])

    def _close(self) -> None:
        self.open = False
        self.page = None
        self.state = "GameplayNoMenu"
        self.commands = []


class FakeReader:
    def __init__(self, game: FakeGame):
        self.game = game

    def read(self):
        if not self.game.open:
            return Snapshot(state="GameplayNoMenu", is_open=False, detail="menu closed")
        detail = f"{self.game.state or 'unmapped page'} [{','.join(self.game.commands)}]"
        return Snapshot(state=self.game.state, is_open=True,
                        commands=self.game.commands, detail=detail)


class FlakyReader(FakeReader):
    """FakeReader that gives preset snapshots after a given number of key presses."""

    def __init__(self, game: FakeGame, injections: dict):
        super().__init__(game)
        self.injections = {str(k): list(v) for k, v in injections.items()}

    def read(self):
        key = str(len(self.game.pressed))
        if self.injections.get(key):
            return self.injections[key].pop(0)
        return super().read()


SCENARIOS = [
    # (target menu, spoken text, expected pressed keys, expected success)
    ("ground", "Fall in on me", ["mouse3", "2", "1"], True),
    ("doorway", "Fall in on me", ["mouse3", "mouse3"], False),
    ("door", "Red secure that evidence", ["f7", "mouse3", "mouse3"], False),
    ("door", "Stack up on the left side of the door", ["mouse3", "1", "2"], True),
    ("doorway", "Stack up on the door", ["mouse3", "1", "4"], True),
    ("trapped", "Wedge that door", ["mouse3", "7"], True),
    ("trapped", "Open the door", ["mouse3", "9"], True),
    ("trapped", "Disarm the trap", ["mouse3", "6"], True),
    ("door", "Open and clear it", ["mouse3", "2", "1"], True),
    ("doorway", "Open and clear", ["mouse3", "2", "1"], True),
    ("door", "Breach with a kick and a flashbang", ["mouse3", "3", "1", "2"], True),
    ("door", "Breach with C2 and clear with CS gas", ["mouse3", "3", "3", "4"], True),
    ("door", "Pick the lock", ["mouse3", "mouse3"], False),
    ("locked", "Pick the lock", ["mouse3", "2"], True),
    ("locked", "Stack up on the left side of the door", ["mouse3", "1", "2"], True),
    ("locked", "Mirror under the door", ["mouse3", "5"], True),
    ("locked", "Breach with a kick", ["mouse3", "3", "1", "1"], True),
    ("locked", "Kick the door down.", ["mouse3", "3", "1", "1"], True),
    ("locked", "Breach with a kick and a flashbang", ["mouse3", "3", "1", "2"], True),
    ("locked", "Open the door and clear it", ["mouse3", "mouse3"], False),
    ("ground_break", "Fall in on me", ["mouse3", "2"], False),
    ("door", "Disarm the trap", ["mouse3", "mouse3"], False),
    ("ground", "Stack up on the door", ["mouse3", "mouse3"], False),
    ("ground", "Deploy CS gas", ["mouse3", "5", "3"], True),
    ("ground", "Search and secure", ["mouse3", "6"], True),
    ("ground", "Red secure that evidence", ["f7", "mouse3", "6"], True),
    ("ground", "Move over there", ["mouse3", "1"], True),
    ("ground", "Hold position", ["mouse3", "4"], True),
    ("npc", "Taser him", ["mouse3", "3", "1"], True),
    ("npc", "Restrain him", ["mouse3", "1"], True),
    ("npc", "Move him to the exit", ["mouse3", "5"], True),
    ("officer", "Focus on the door", ["mouse3", "2", "3"], True),
    ("officer_shield", "Raise your shield", ["mouse3", "5"], True),
    ("officer_shield", "Holster your shield", ["mouse3", "5"], True),
    ("officer", "Raise your shield", ["mouse3", "mouse3"], False),
    ("officer", "Blue team, move here", ["f6", "mouse3", "1", "1"], True),
    ("doorway", "Mirror under the door", ["mouse3", "mouse3"], False),
    ("door", "Mirror under the door", ["mouse3", "5"], True),
    ("door", "Wedge the door", ["mouse3", "6"], True),
    ("door", "Remove the wedge", ["mouse3", "mouse3"], False),
    ("door", "Scan the door", ["mouse3", "4", "2"], True),
    ("door", "Blue team, clear it", ["f6", "mouse3", "2", "1"], True),
]


# The command menu is opened as soon as speech ends (before Whisper finishes).
# The command must use that open menu and must never send a second middle click
# while the menu is open (that click would close it).
_PREOPEN_SCENARIOS = [
    # (target menu, spoken text, menu already open from the early click,
    #  expected pressed keys, expected success)
    ("door", "Open and clear it", True, ["mouse3", "2", "1"], True),
    ("ground", "Fall in on me", True, ["mouse3", "2", "1"], True),
    ("door", "Pick the lock", True, ["mouse3", "mouse3"], False),
    ("door", "Open and clear it", False, ["mouse3", "2", "1"], True),
]


# Mid-transition reads the real game can give: an unknown state (null pawn) right
# after a key, or a half-built page for one poll.
_NOISE_SCENARIOS = [
    ("door", "Stack up on the door", ["mouse3", "1", "4"], True,
     {"2": [Snapshot(state=None, is_open=None, detail="null object before 'bIsSwatCommandOpen'")]}),
    ("ground", "Fall in on me", ["mouse3", "2", "1"], True,
     {"2": [Snapshot(state="ThroughOpeningCommandMenu", is_open=True, commands=["None", "None"])]}),
    ("ground", "Move over there", ["mouse3", "1"], True,
     {"0": [Snapshot(state=None, is_open=None, detail="null object before 'bIsSwatCommandOpen'")]}),
]


def run_state_selftest(cfg: dict, parse_fn, run_action_fn, verbose: bool = False) -> int:
    failures = 0
    for target, text, expected_keys, expected_ok in SCENARIOS:
        game = FakeGame(target)
        reader = FakeReader(game)
        plan = parse_fn(text)
        got_keys = []
        ok = False
        note = ""
        if plan is not None and plan.actions:
            action = plan.actions[0]
            team_keys = cfg.get("keys", {}).get("teams", {"gold": "f5", "blue": "f6", "red": "f7"})
            if plan.team:
                game.press(team_keys[plan.team])
            def send(key, settle=True):
                game.press(key)

            capture = io.StringIO()
            with contextlib.redirect_stdout(capture):
                result = run_action_fn(action, cfg, reader, send, verbose)
            got_keys = list(game.pressed)
            ok = result == "ok"
            note = capture.getvalue().strip().splitlines()[0] if capture.getvalue().strip() else ""
        else:
            note = "parser found no command"
        if got_keys != expected_keys or ok != expected_ok:
            failures += 1
            print(f"FAIL [{target}] {text!r}")
            print(f"   want pressed={expected_keys} ok={expected_ok}")
            print(f"   got  pressed={got_keys} ok={ok}")
            if note:
                print(f"   said: {note}")
        elif verbose:
            print(f"ok [{target}] {text!r} -> {' '.join(got_keys)}")
    total = len(SCENARIOS)
    print(f"{total - failures}/{total} state-aware menu scenarios passed")
    noise_failures = 0
    for target, text, expected_keys, expected_ok, injections in _NOISE_SCENARIOS:
        game = FakeGame(target)
        reader = FlakyReader(game, injections)
        plan = parse_fn(text)
        got_keys = []
        ok = False
        if plan is not None and plan.actions:
            action = plan.actions[0]
            if plan.team:
                team_keys = cfg.get("keys", {}).get("teams", {"gold": "f5", "blue": "f6", "red": "f7"})
                game.press(team_keys[plan.team])
            def send(key, settle=True):
                game.press(key)

            with contextlib.redirect_stdout(io.StringIO()):
                result = run_action_fn(action, cfg, reader, send, verbose)
            got_keys = list(game.pressed)
            ok = result == "ok"
        if got_keys != expected_keys or ok != expected_ok:
            noise_failures += 1
            print(f"FAIL [noise {target}] {text!r}")
            print(f"   want pressed={expected_keys} ok={expected_ok}")
            print(f"   got  pressed={got_keys} ok={ok}")
        elif verbose:
            print(f"ok [noise {target}] {text!r} -> {' '.join(got_keys)}")
    noise_total = len(_NOISE_SCENARIOS)
    print(f"{noise_total - noise_failures}/{noise_total} transition-noise scenarios passed")

    preopen_failures = 0
    fast_cfg = copy.deepcopy(cfg)
    fast_cfg.setdefault("state_reader", {})["transition_timeout_ms"] = 40
    fast_cfg["state_reader"]["poll_ms"] = 2
    for target, text, early_click, expected_keys, expected_ok in _PREOPEN_SCENARIOS:
        game = FakeGame(target)
        reader = FakeReader(game)
        if early_click:
            game.press("mouse3")
        plan = parse_fn(text)
        got_keys = []
        ok = False
        if plan is not None and plan.actions:
            action = plan.actions[0]

            def send(key, settle=True):
                game.press(key)

            with contextlib.redirect_stdout(io.StringIO()):
                result = run_action_fn(action, fast_cfg, reader, send, verbose,
                                       preopened=True)
            got_keys = list(game.pressed)
            ok = result == "ok"
        if got_keys != expected_keys or ok != expected_ok:
            preopen_failures += 1
            print(f"FAIL [early open {target}] {text!r}")
            print(f"   want pressed={expected_keys} ok={expected_ok}")
            print(f"   got  pressed={got_keys} ok={ok}")
        elif verbose:
            print(f"ok [early open {target}] {text!r} -> {' '.join(got_keys)}")
    preopen_total = len(_PREOPEN_SCENARIOS)
    print(f"{preopen_total - preopen_failures}/{preopen_total} early-open scenarios passed")
    return failures + noise_failures + preopen_failures
