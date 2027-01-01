#!/usr/bin/env python3
"""Voice commands for Ready or Not using natural speech.

Speak a sentence like "Blue team, stack up on the left side of the door" or
"Red team, breach with a kick and a flashbang" while you look at the door, the
ground, or the person you want to command. The app listens to your microphone,
transcribes your words with a local Whisper speech model, and sends the normal
in-game command-menu keys to the game window. Nothing is sent when Ready or Not
is not the active window.

The in-game commander voice (Judge) is muted separately through the game's own
VO_MOD folder, which this project sets up with mute-commander.bat.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import statistics
import sys
import time
from collections import deque
from pathlib import Path

from menus import (ACTION_SPECS, OptionUnavailable, STATE_LABELS, STATE_OPTIONS,
                   resolve_option_key)
from parser import Action, Plan, parse

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
TARGET_RATE = 16000


# --- Configuration -----------------------------------------------------------

def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# --- Speech detection --------------------------------------------------------

def _db(block) -> float:
    import numpy as np
    rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)) + 1e-12))
    return 20.0 * math.log10(rms + 1e-12)


class SpeechDetector:
    """Energy-based voice activity detector that cuts one utterance at a time."""

    def __init__(self, sample_rate: int, acfg: dict, noise_db: float):
        self.frame_ms = float(acfg.get("frame_ms", 30))
        self.start_db = max(float(acfg["speech_start_db"]),
                            noise_db + float(acfg.get("noise_margin_start_db", 9.0)))
        self.end_db = max(float(acfg["speech_end_db"]),
                          noise_db + float(acfg.get("noise_margin_end_db", 5.0)))
        if self.end_db >= self.start_db:
            self.end_db = self.start_db - 3.0
        self.min_speech = max(1, int(acfg["min_speech_ms"] / self.frame_ms))
        self.trail = max(1, int(acfg["trailing_silence_ms"] / self.frame_ms))
        self.max_frames = max(1, int(acfg["max_utterance_ms"] / self.frame_ms))
        pre_roll = max(1, int(acfg.get("pre_roll_ms", 300) / self.frame_ms))
        self.frames: list = []
        self.pre_roll = deque(maxlen=pre_roll)
        self.in_speech = False
        self.silent = 0
        self.loud = 0
        self.cooldown = 0

    def feed(self, block):
        """Add one audio frame. Returns a complete utterance, or None."""
        if self.cooldown > 0:
            self.cooldown -= 1
            self.pre_roll.append(block)
            return None

        level = _db(block)
        if not self.in_speech:
            self.pre_roll.append(block)
            if level >= self.start_db:
                self.in_speech = True
                self.frames = list(self.pre_roll)
                self.silent = 0
                self.loud = 1
            return None

        self.frames.append(block)
        if level < self.end_db:
            self.silent += 1
        else:
            self.silent = 0
            self.loud += 1

        if self.silent < self.trail and len(self.frames) < self.max_frames:
            return None

        frames = self.frames
        self.in_speech = False
        self.frames = []
        self.pre_roll.clear()
        # Short cooldown so a loud room echo does not start a second phrase.
        frame_len = len(block) if len(block) else 1
        self.cooldown = max(1, int(0.25 * TARGET_RATE / frame_len))

        if self.loud < self.min_speech:
            return None

        keep_tail = max(1, int(self.trail * 0.65))
        keep = max(1, min(len(frames), len(frames) - self.silent + keep_tail))
        import numpy as np
        return np.concatenate(frames[:keep])


# --- Audio helpers -----------------------------------------------------------

def resample_to_16k(audio, sample_rate: int):
    import numpy as np
    audio = np.asarray(audio, dtype=np.float32)
    if sample_rate == TARGET_RATE or len(audio) == 0:
        return audio
    n = max(1, int(round(len(audio) * TARGET_RATE / sample_rate)))
    old_x = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
    new_x = np.linspace(0.0, 1.0, num=n, endpoint=False)
    return np.interp(new_x, old_x, audio).astype(np.float32)


def _game_mic_name(cfg: dict) -> str:
    path = os.path.expandvars(cfg.get("game", {}).get("game_user_settings", ""))
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.strip().startswith("InputAudioDevice="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def list_devices() -> None:
    import sounddevice as sd
    print("Input devices:")
    for idx, info in enumerate(sd.query_devices()):
        if info["max_input_channels"] > 0:
            try:
                api = sd.query_hostapis(info["hostapi"])["name"]
            except Exception:
                api = "?"
            print(f"  [{idx:3d}] {info['name']}  ({api}, {int(info['default_samplerate'])} Hz)")
    try:
        default_in = sd.default.device[0]
        if default_in is not None and default_in >= 0:
            print(f"Default input: [{default_in}] {sd.query_devices(int(default_in))['name']}")
    except Exception:
        pass


def resolve_device(cfg: dict, override=None):
    """Pick the microphone: explicit choice, then the game's mic setting, then system default."""
    import sounddevice as sd
    devices = sd.query_devices()
    want = override if override not in (None, "") else cfg.get("audio", {}).get("device", "auto")

    if isinstance(want, int) or (isinstance(want, str) and want.strip().isdigit()):
        idx = int(want)
        if idx < 0 or idx >= len(devices) or devices[idx]["max_input_channels"] < 1:
            raise RuntimeError(f"Device {idx} is not an input device. Use --list-devices.")
        return idx, devices[idx]

    candidates = []
    if isinstance(want, str) and want.strip().lower() not in ("", "auto"):
        candidates = [want.strip()]
    elif cfg.get("game", {}).get("mic_from_game_settings", True):
        mic = _game_mic_name(cfg)
        if mic:
            candidates = [mic]

    hits = []
    for cand in candidates:
        c = cand.lower()
        for idx, info in enumerate(devices):
            if info["max_input_channels"] < 1:
                continue
            nm = info["name"].lower()
            if c in nm or nm in c:
                hits.append((idx, info))
    if hits:
        try:
            hostapi = sd.default.hostapi
        except Exception:
            hostapi = None
        for idx, info in hits:
            if info["hostapi"] == hostapi:
                return idx, info
        return hits[0]

    default_in = sd.default.device[0]
    if default_in is None or int(default_in) < 0:
        raise RuntimeError("No default microphone found. Use --list-devices and --device.")
    return int(default_in), devices[int(default_in)]


def _open_input(sd, idx: int, info: dict, frame_ms: float, queue_obj):
    """Open a mono microphone stream at the device's own rate."""
    sr = int(round(float(info.get("default_samplerate") or 48000)))
    frame = max(1, int(sr * frame_ms / 1000))
    channels = 1
    if int(info.get("max_input_channels", 1)) < 1:
        raise RuntimeError("Selected device has no input channels.")
    stream = sd.InputStream(device=idx, samplerate=sr, channels=channels, dtype="float32",
                            blocksize=frame, callback=lambda indata, n, t, s: queue_obj.put(indata[:, 0].copy()))
    return stream, sr, frame


# --- Speech recognition ------------------------------------------------------

class FasterWhisperModel:
    """faster-whisper model on the CPU (same Whisper weights, faster engine)."""
    kind = "faster"

    def __init__(self, model, name: str):
        self.model = model
        self.name = name


def _load_faster(wcfg: dict, name: str):
    from faster_whisper import WhisperModel
    return FasterWhisperModel(
        WhisperModel(name, device="cpu",
                     compute_type=wcfg.get("compute_type", "int8"),
                     cpu_threads=int(wcfg.get("cpu_threads", 0) or 0)),
        name)


def load_model(cfg: dict, override: str | None = None):
    wcfg = cfg.get("whisper", {})
    name = override or wcfg.get("model", "base.en")
    engine = str(wcfg.get("engine", "auto")).lower()
    if engine in ("auto", "faster-whisper", "faster_whisper", "faster"):
        try:
            return _load_faster(wcfg, name)
        except ImportError:
            if engine != "auto":
                print("faster-whisper is not installed; using openai-whisper.")
        except Exception as exc:
            fallback = wcfg.get("fallback_model")
            if fallback and fallback != name:
                try:
                    model = _load_faster(wcfg, fallback)
                    print(f"Could not load faster-whisper model '{name}' ({exc}). "
                          f"Using '{fallback}' instead.")
                    return model
                except Exception:
                    pass
            print(f"faster-whisper could not load '{name}' ({exc}); using openai-whisper.")
    import whisper
    try:
        return whisper.load_model(name, device="cpu")
    except Exception as exc:
        fallback = wcfg.get("fallback_model")
        if fallback and fallback != name:
            print(f"Could not load Whisper model '{name}' ({exc}). Using '{fallback}' instead.")
            return whisper.load_model(fallback, device="cpu")
        raise


def transcribe(model, audio, wcfg: dict) -> str:
    import numpy as np
    audio = np.asarray(audio, dtype=np.float32)
    if audio.size == 0:
        return ""
    peak = float(np.max(np.abs(audio)))
    if peak > 1e-4:
        audio = audio * (0.9 / peak)
    pad_ms = float(wcfg.get("tail_pad_ms", 100))
    if pad_ms > 0:
        audio = np.concatenate([audio, np.zeros(int(pad_ms / 1000.0 * TARGET_RATE), dtype=np.float32)])
    if getattr(model, "kind", "") == "faster":
        segments, _info = model.model.transcribe(
            audio,
            language=wcfg.get("language", "en"),
            beam_size=int(wcfg.get("beam_size", 1)),
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            initial_prompt=wcfg.get("initial_prompt") or None,
            without_timestamps=True,
            vad_filter=False,
            no_speech_threshold=0.6,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
    result = model.transcribe(
        audio,
        language=wcfg.get("language", "en"),
        fp16=False,
        beam_size=int(wcfg.get("beam_size", 1)),
        best_of=1,
        temperature=0.0,
        condition_on_previous_text=False,
        initial_prompt=wcfg.get("initial_prompt") or None,
        without_timestamps=True,
        no_speech_threshold=0.6,
    )
    return (result.get("text") or "").strip()


# --- Input execution ---------------------------------------------------------

class GameLostFocus(Exception):
    pass


class GameTiming:
    """Learns how fast the game answers a key, and sets the key gap from it.

    The gap between two keys that are not followed by a menu state check (for
    example the team key before the menu-open key) follows the measured time the
    game needs to react. A high frame rate gives a short gap; a low frame rate
    gives a longer gap automatically.
    """

    def __init__(self, cfg: dict):
        timing = cfg.get("timing", {}) or {}
        adaptive = timing.get("adaptive_gap", {}) or {}
        self.key_hold_ms = float(timing.get("key_hold_ms", 40))
        self.fallback_ms = float(timing.get("between_keys_ms", 130))
        self.enabled = bool(adaptive.get("enabled", True))
        self.frames = float(adaptive.get("frames", 4))
        self.min_ms = float(adaptive.get("min_ms", 60))
        self.max_ms = float(adaptive.get("max_ms", 220))
        self.reaction_ms: float | None = None

    def observe(self, roundtrip_ms: float) -> None:
        """Record one key-to-menu-change time (the key hold is included)."""
        if not self.enabled or roundtrip_ms <= 0 or roundtrip_ms > 400:
            return
        reaction = max(0.0, roundtrip_ms - self.key_hold_ms)
        if self.reaction_ms is None:
            self.reaction_ms = reaction
        else:
            self.reaction_ms = 0.75 * self.reaction_ms + 0.25 * reaction

    def gap_ms(self) -> float:
        if not self.enabled or self.reaction_ms is None:
            return self.fallback_ms
        return max(self.min_ms, min(self.max_ms, self.frames * self.reaction_ms))


def _state_label(state: str | None) -> str:
    if not state:
        return "unrecognised menu"
    return STATE_LABELS.get(state, state.replace("CommandMenu", " menu").replace("Submenu", " submenu"))


def _wait_for(reader, timeout_ms: float, poll_s: float, predicate):
    deadline = time.time() + timeout_ms / 1000.0
    while True:
        snap = reader.read()
        if not snap.available or predicate(snap):
            return snap
        if time.time() >= deadline:
            return snap
        time.sleep(poll_s)


def _wait_for_change(reader, previous, timeout_ms: float, poll_s: float):
    """Wait until the game shows a new, stable menu (or the timeout ends).

    During a menu transition the game can return an unknown state (null pawn)
    or a half-built page for a moment. Those reads are ignored, and a change
    counts only when two reads in a row agree.
    """
    deadline = time.time() + timeout_ms / 1000.0
    last = None
    while True:
        snap = reader.read()
        known = (not snap.available) or snap.is_open is not None
        changed = (snap.is_open != previous.is_open
                   or snap.state != previous.state or snap.commands != previous.commands)
        if known and changed:
            if (last is not None and last.is_open == snap.is_open
                    and last.state == snap.state and last.commands == snap.commands):
                return snap
            last = snap
        else:
            last = None
        if time.time() >= deadline:
            return snap
        time.sleep(poll_s)


def _close_menu(reader, menu_key: str, press, timeout_ms: float,
                poll_s: float = 0.025) -> None:
    """Close the command menu, but only when the game shows it open.

    The open state must be seen twice in a row. If the game already closed the
    menu (a command just finished), no click is sent: a middle click on the
    closed menu would open it again.
    """
    snap = reader.read()
    if not (snap.available and snap.is_open is True):
        return
    time.sleep(poll_s)
    snap = reader.read()
    if not (snap.available and snap.is_open is True):
        return
    press(menu_key, settle=False)
    _wait_for(reader, timeout_ms, poll_s, lambda s: s.is_open is False)


def execute_action_stateful(action: Action, cfg: dict, reader, press,
                            verbose: bool = False, timing=None,
                            preopened: bool = False) -> str:
    """Run one action, checking the game's real menu before sending each key.

    `preopened` is True when the menu-open click was already sent before the
    speech was transcribed. In that case the menu is not clicked a second time.

    Returns "ok", "abort" (not possible right now, menu closed) or "fallback"
    (state reader unavailable, caller should use fixed keys).
    """
    keys = cfg.get("keys", {})
    sr = cfg.get("state_reader", {})
    timeout_ms = float(sr.get("transition_timeout_ms", 700))
    poll_s = float(sr.get("poll_ms", 25)) / 1000.0
    menu_key = keys.get("menu_open", "mouse3")
    numbers = keys.get("numbers", {})

    started = preopened
    press_started_at = None

    def lost() -> str:
        if not started:
            return "fallback"
        print("  Stopped: lost the game menu state mid-command.")
        return "abort"

    def send(key) -> None:
        nonlocal press_started_at
        press_started_at = time.perf_counter()
        press(key, settle=False)

    def observe() -> None:
        # Learn how fast the game answered the key, to set the next key gap.
        if timing is not None and press_started_at is not None:
            timing.observe((time.perf_counter() - press_started_at) * 1000.0)

    def wait_change(previous):
        new = _wait_for_change(reader, previous, timeout_ms, poll_s)
        if new.available and (new.is_open != previous.is_open
                              or new.state != previous.state
                              or new.commands != previous.commands):
            observe()
        return new

    spec = ACTION_SPECS.get(action.name)
    if spec is None:
        if preopened:
            _close_menu(reader, menu_key, press, timeout_ms, poll_s)
            print(f"  No menu rule for '{action.name}'; menu closed.")
            return "abort"
        print(f"  No menu rule for '{action.name}'; using fixed keys.")
        return "fallback"

    snap = reader.read()
    if not snap.available:
        if preopened:
            print("  Stopped: lost the game menu state after opening the menu early.")
            return "abort"
        return "fallback"
    if snap.is_open is None:
        # The pawn or player object can be null for a moment (respawn, cutscene).
        snap = _wait_for(reader, 500, poll_s, lambda s: s.is_open is not None)
        if not snap.available:
            return "abort" if preopened else "fallback"
    if snap.state == "EscapeMenu":
        print("  Skipped: the pause menu is open.")
        return "abort"
    if snap.is_open is None:
        print(f"  Skipped: cannot read the command menu state ({snap.detail}).")
        return "abort"

    if not snap.is_open and preopened:
        # The early menu-open click went out when speech ended. Give the game
        # the normal time to show the menu. Do not click again: a second click
        # on an open menu closes it.
        snap = _wait_for(reader, timeout_ms, poll_s, lambda s: s.is_open is True)
        if not snap.available:
            print("  Stopped: lost the game menu state mid-command.")
            return "abort"
    if not snap.is_open:
        started = True
        send(menu_key)
        snap = _wait_for(reader, timeout_ms, poll_s, lambda s: s.is_open is True)
        if not snap.available:
            return lost()
        if snap.is_open is not True:
            print(f"  Skipped: the command menu did not open ({snap.detail}).")
            return "abort"
        observe()
    # An interaction prompt (the F prompt) can cover the menu on the first click.
    if snap.state == "InteractionPrompt":
        send(menu_key)
        snap = _wait_for(reader, timeout_ms, poll_s,
                         lambda s: s.is_open is True and s.state not in (None, "InteractionPrompt"))
        if not snap.available:
            return lost()
        observe()
    if snap.state in (None, "InteractionPrompt", "BlankMenu"):
        _close_menu(reader, menu_key, press, timeout_ms, poll_s)
        print(f"  Skipped: no command menu is available here ({snap.detail}).")
        return "abort"
    allowed_states = tuple(spec.states) + tuple(spec.variants.keys())
    if snap.state not in allowed_states:
        _close_menu(reader, menu_key, press, timeout_ms, poll_s)
        print(f"  Skipped: '{action.name}' is not available in the {_state_label(snap.state)}.")
        print("  Look at the right target first: this command needs the "
              + " or ".join(dict.fromkeys(_state_label(s) for s in allowed_states)) + ".")
        return "abort"
    if verbose:
        print(f"  Menu: {snap.detail}")

    started = True
    steps = spec.variants.get(snap.state, spec.steps)
    page = snap
    for index, step in enumerate(steps):
        if isinstance(step, str):
            role = step
        else:
            parser_key = (action.steps[1 + index]
                          if 1 + index < len(action.steps) else next(iter(step)))
            if parser_key not in step:
                _close_menu(reader, menu_key, press, timeout_ms, poll_s)
                print(f"  Skipped: no menu rule for '{action.name}' step {index + 1}.")
                return "abort"
            role = step[parser_key]
            if role is None:
                # Direct number key (the game hides this submenu's labels).
                send(numbers.get(parser_key, parser_key))
                page = wait_change(page)
                if not page.available:
                    return lost()
                if page.is_open is not True and index + 1 < len(steps):
                    print(f"  Stopped: the menu closed before '{action.name}' finished; "
                          "no more keys sent.")
                    return "abort"
                continue

        try:
            option_key = resolve_option_key(role, page.state, page.commands)
        except OptionUnavailable as exc:
            _close_menu(reader, menu_key, press, timeout_ms, poll_s)
            if role not in (STATE_OPTIONS.get(page.state) or {}):
                print(f"  Skipped: '{action.name}' is not available in the "
                      f"{_state_label(page.state)}.")
            else:
                print(f"  Skipped '{action.name}': {exc}.")
            return "abort"

        send(numbers.get(option_key, option_key))
        previous = page
        page = wait_change(previous)
        if not page.available:
            return lost()
        if page.is_open is not True:
            # A finished command closes the menu by itself. If steps remain, the
            # game closed the menu early (target lost or not valid), so stop.
            if index + 1 < len(steps):
                print(f"  Stopped: the menu closed before '{action.name}' finished; "
                      "no more keys sent.")
                return "abort"
            break
        if page.state == previous.state and page.commands == previous.commands:
            _close_menu(reader, menu_key, press, timeout_ms, poll_s)
            print(f"  '{action.name}' did not respond in the {_state_label(previous.state)}; menu closed.")
            return "abort"

    # A finished command closes the menu by itself. Do not send a close click
    # after a command that worked: a middle click on the closed menu would open
    # it again. Only close the menu if the game kept it open.
    if page.is_open is not False:
        closed = _wait_for(reader, timeout_ms, poll_s, lambda s: s.is_open is False)
        if not closed.available:
            return lost()
        if closed.is_open is not False:
            print(f"  Note: the command menu stayed open after '{action.name}'.")
            _close_menu(reader, menu_key, press, timeout_ms, poll_s)
    return "ok"


def execute_action_blind(action: Action, cfg: dict, press) -> None:
    """Old behavior: send the fixed key sequence without checking the game menu."""
    keys = cfg.get("keys", {})
    numbers = keys.get("numbers", {})
    for step in action.steps:
        if step == "yell":
            press(keys.get("use_or_yell", "f"))
        elif step == "menu":
            press(keys.get("menu_open", "mouse3"))
        else:
            press(numbers.get(step, step))


def execute(plan: Plan, cfg: dict, reader=None, verbose: bool = False,
            timing=None, preopened: bool = False) -> bool:
    """Send the plan's keys to the game. Returns True when input was sent.

    `preopened` is True when the command menu was opened as soon as speech
    ended, before the words were transcribed.
    """
    from win_input import game_focused, press_key
    game_name = cfg.get("game", {}).get("name_contains", "ReadyOrNot")
    keys = cfg.get("keys", {})
    timing_cfg = cfg.get("timing", {})
    hold = float(timing_cfg.get("key_hold_ms", 40))
    team_gap = float(timing_cfg.get("team_to_menu_ms", 80))
    team_keys = {"red": "f7", "blue": "f6", "gold": "f5"}
    sr = cfg.get("state_reader", {})
    timeout_ms = float(sr.get("transition_timeout_ms", 1000))
    poll_s = float(sr.get("poll_ms", 25)) / 1000.0
    if timing is None:
        timing = GameTiming(cfg)

    if not game_focused(game_name):
        print("  Skipped: Ready or Not is not the active window.")
        return False

    def press(key, settle: bool = True) -> None:
        if not game_focused(game_name):
            raise GameLostFocus()
        press_key(str(key), hold)
        if settle:
            time.sleep(timing.gap_ms() / 1000.0)

    sent_any = False
    try:
        if plan.team:
            if preopened and reader is not None:
                # The menu was opened early, before the team was known. Close
                # it, so the team key is pressed with the menu closed, as before.
                _close_menu(reader, keys.get("menu_open", "mouse3"), press,
                            timeout_ms, poll_s)
                preopened = False
            press(keys.get("teams", {}).get(plan.team, team_keys[plan.team]), settle=False)
            time.sleep(max(team_gap, timing.gap_ms()) / 1000.0)
            sent_any = True
        for index, action in enumerate(plan.actions):
            if index > 0:
                time.sleep(float(timing_cfg.get("between_actions_ms", 350)) / 1000.0)
            if action.steps and action.steps[0] == "yell":
                if preopened and reader is not None:
                    _close_menu(reader, keys.get("menu_open", "mouse3"), press,
                                timeout_ms, poll_s)
                    preopened = False
                press(keys.get("use_or_yell", "f"), settle=False)
                sent_any = True
                continue
            result = None
            if reader is not None:
                result = execute_action_stateful(action, cfg, reader, press, verbose,
                                                 timing=timing,
                                                 preopened=preopened and index == 0)
            if result == "ok":
                sent_any = True
            elif result == "abort":
                return sent_any
            else:
                execute_action_blind(action, cfg, press)
                sent_any = True
            preopened = False
    except GameLostFocus:
        print("  Stopped: Ready or Not lost focus.")
        return sent_any
    return sent_any


# --- Early menu open ---------------------------------------------------------

def preopen_menu(cfg: dict, reader) -> bool:
    """Open the command menu as soon as speech ends, while Whisper works.

    Returns True when the menu-open click was sent. The state check in
    execute_action_stateful still checks the real menu before each command key,
    so a wrong or lost menu is refused as before.
    """
    if reader is None:
        return False
    sr = cfg.get("state_reader", {}) or {}
    if not sr.get("early_open", True):
        return False
    from win_input import game_focused, press_key
    game_name = cfg.get("game", {}).get("name_contains", "ReadyOrNot")
    if not game_focused(game_name):
        return False
    snap = reader.read()
    if not snap.available or snap.is_open is not False:
        return False
    press_key(str(cfg.get("keys", {}).get("menu_open", "mouse3")),
              float(cfg.get("timing", {}).get("key_hold_ms", 40)))
    return True


def _close_preopened_menu(cfg: dict, reader) -> None:
    """Close the early-opened menu if it is still open (no command matched)."""
    if reader is None:
        return
    from win_input import game_focused, press_key
    sr = cfg.get("state_reader", {}) or {}
    timing_cfg = cfg.get("timing", {}) or {}
    game_name = cfg.get("game", {}).get("name_contains", "ReadyOrNot")
    hold = float(timing_cfg.get("key_hold_ms", 40))
    timeout_ms = float(sr.get("transition_timeout_ms", 1000))
    poll_s = float(sr.get("poll_ms", 25)) / 1000.0

    def press(key, settle: bool = True) -> None:
        if not game_focused(game_name):
            raise GameLostFocus()
        press_key(str(key), hold)

    try:
        _close_menu(reader, cfg.get("keys", {}).get("menu_open", "mouse3"),
                    press, timeout_ms, poll_s)
    except GameLostFocus:
        pass


# --- Modes -------------------------------------------------------------------

def handle_text(text: str, cfg: dict, dry_run: bool, reader=None, verbose: bool = False,
                timing=None, preopened: bool = False) -> bool:
    text = text.strip()
    if not text:
        return False
    plan = parse(text)
    print(f'Heard: "{text}"')
    if plan is None:
        print("  No command matched.")
        return False
    print("  Plan: " + plan.describe())
    if dry_run:
        print("  Dry run: no keys sent.")
        return False
    execute(plan, cfg, reader=reader, verbose=verbose, timing=timing,
            preopened=preopened)
    return True


def run_listen(cfg: dict, args) -> int:
    import sounddevice as sd
    model = load_model(cfg, args.model)
    timing = GameTiming(cfg)
    idx, info = resolve_device(cfg, args.device)
    acfg = cfg.get("audio", {})
    q: queue.Queue = queue.Queue()
    stream, sr, frame = _open_input(sd, idx, info, float(acfg.get("frame_ms", 30)), q)

    reader = None
    if not getattr(args, "blind", False) and cfg.get("state_reader", {}).get("enabled", True):
        from game_state import GameStateReader
        reader = GameStateReader(
            process_pattern=(cfg.get("state_reader", {}) or {}).get("process_pattern") or None)
        try:
            reader.connect()
            print("Game state reader: connected. Commands are checked against the real menu.")
        except Exception as exc:
            print(f"Game state reader not ready yet ({exc}).")
            print("It connects when the game is running; until then fixed keys are used.")

    print("Ready or Not Voice Commander")
    print(f"Mic: [{idx}] {info['name']} @ {sr} Hz")
    with stream:
        print("Calibrating microphone - stay quiet for a moment...")
        levels = []
        for _ in range(max(5, int(0.8 * sr / frame))):
            try:
                levels.append(_db(q.get(timeout=1.0)))
            except queue.Empty:
                pass
        noise = statistics.median(levels) if levels else -60.0
        det = SpeechDetector(sr, acfg, noise)
        print(f"Silence floor {noise:.1f} dBFS. Speech starts above {det.start_db:.1f} dBFS.")
        print("Listening. Look at your target, speak, and pause. Press Ctrl+C to stop.\n")
        while True:
            try:
                block = q.get(timeout=0.5)
            except queue.Empty:
                continue
            audio = det.feed(block)
            if audio is None:
                continue
            if cfg.get("game", {}).get("only_when_game_focused", True):
                from win_input import game_focused
                if not game_focused(cfg.get("game", {}).get("name_contains", "ReadyOrNot")):
                    print("(speech heard, but Ready or Not is not the active window - ignored)")
                    continue
            audio16 = resample_to_16k(audio, sr)
            preopened = False
            if not args.dry_run and not getattr(args, "blind", False):
                # Open the menu now, while Whisper transcribes the words.
                preopened = preopen_menu(cfg, reader)
            transcribe_started = time.perf_counter()
            text = transcribe(model, audio16, cfg.get("whisper", {}))
            if text:
                print(f"  (speech to text: {(time.perf_counter() - transcribe_started) * 1000:.0f} ms)")
                handle_text(text, cfg, args.dry_run, reader=reader,
                            verbose=args.verbose, timing=timing, preopened=preopened)
            if preopened:
                _close_preopened_menu(cfg, reader)
    return 0



def mic_test(cfg: dict, args) -> int:
    import sounddevice as sd
    idx, info = resolve_device(cfg, args.device)
    acfg = cfg.get("audio", {})
    q: queue.Queue = queue.Queue()
    stream, sr, _frame = _open_input(sd, idx, info, float(acfg.get("frame_ms", 30)), q)
    print(f"Mic: [{idx}] {info['name']} @ {sr} Hz")
    levels = []
    with stream:
        end = time.time() + max(1.0, args.seconds)
        while time.time() < end:
            try:
                block = q.get(timeout=0.5)
            except queue.Empty:
                continue
            level = _db(block)
            levels.append(level)
            bar = "#" * max(0, min(40, int((level + 70) / 2)))
            print(f"  {level:6.1f} dBFS {bar}")
    if levels:
        print(f"Ambient median: {statistics.median(levels):.1f} dBFS (speech should be clearly louder)")
    return 0


def simulate_wav(cfg: dict, args) -> int:
    import soundfile as sf
    data, sr = sf.read(args.simulate_wav, always_2d=True, dtype="float32")
    mono = data.mean(axis=1)
    audio = resample_to_16k(mono, sr)
    acfg = dict(cfg.get("audio", {}))
    acfg["speech_start_db"] = -45.0
    acfg["speech_end_db"] = -55.0
    acfg["max_utterance_ms"] = 15000
    det = SpeechDetector(TARGET_RATE, acfg, -70.0)
    frame = max(1, int(TARGET_RATE * float(acfg.get("frame_ms", 30)) / 1000))
    chunks = []
    for i in range(0, len(audio) - frame + 1, frame):
        out = det.feed(audio[i:i + frame])
        if out is not None:
            chunks.append(out)
    if not chunks:
        chunks = [audio]
    model = load_model(cfg, args.model)
    for chunk in chunks:
        text = transcribe(model, chunk, cfg.get("whisper", {}))
        if not text:
            continue
        plan = parse(text)
        print(f'Heard: "{text}"')
        print("  Plan: " + (plan.describe() if plan else "none (no command matched)"))
        if plan and args.send and not args.dry_run:
            execute(plan, cfg, reader=None, verbose=args.verbose)
    return 0


# --- Self test ---------------------------------------------------------------

SELFTEST_CASES = [
    # (spoken text, expected team, expected list of step lists)
    ("Blue team, stack up on the left side of the door.", "blue", [["menu", "1", "2"]]),
    ("Red team, please stack up on that door.", "red", [["menu", "1", "4"]]),
    ("Everyone stack up split.", "gold", [["menu", "1", "1"]]),
    ("Gold team, kick the door down and clear it.", "gold", [["menu", "3", "1", "1"]]),
    ("Blue team, breach with C2 and clear with CS gas.", "blue", [["menu", "3", "3", "4"]]),
    ("Red team, breach using the shotgun and bang it.", "red", [["menu", "3", "2", "2"]]),
    ("Breach the door with the ram and flashbang it.", None, [["menu", "3", "4", "2"]]),
    ("Breach and clear with a stinger.", None, [["menu", "3", "1", "3"]]),
    ("Blue team open the door.", "blue", [["menu", "8"]]),
    ("Open the door and clear it.", None, [["menu", "2", "1"]]),
    ("Open with a bang.", None, [["menu", "2", "2"]]),
    ("Open the door with a bang.", None, [["menu", "2", "2"]]),
    ("Open the door with a flashbang.", None, [["menu", "2", "2"]]),
    ("Open with a stinger.", None, [["menu", "2", "3"]]),
    ("Open the door with gas.", None, [["menu", "2", "4"]]),
    ("Open with the launcher.", None, [["menu", "2", "6"]]),
    ("Move up to the gas station.", None, [["menu", "1"]]),
    ("Flash and clear.", None, [["menu", "2", "2"]]),
    ("Use the stinger.", None, [["menu", "2", "3"]]),
    ("Close the door.", None, [["menu", "8"]]),
    ("Pick the lock.", None, [["menu", "2"]]),
    ("Mirror under the door.", None, [["menu", "5"]]),
    ("Check under that door.", None, [["menu", "5"]]),
    ("Wedge that door.", None, [["menu", "6"]]),
    ("Disarm the trap.", None, [["menu", "6"]]),
    ("Check it for traps.", None, [["menu", "6"]]),
    ("Check in for traps.", None, [["menu", "6"]]),
    ("Check this door for traps.", None, [["menu", "6"]]),
    ("Remove the wedge from the door.", None, [["menu", "6"]]),
    ("Scan the door.", None, [["menu", "4", "2"]]),
    ("Slice the pie.", None, [["menu", "4", "2"]]),
    ("Slide the door.", None, [["menu", "4", "1"]]),
    ("Quick peek at the door.", None, [["menu", "4", "3"]]),
    ("Blue team, fall in.", "blue", [["menu", "2", "1"]]),
    ("Regroup in double file.", None, [["menu", "2", "2"]]),
    ("On me, diamond formation.", None, [["menu", "2", "3"]]),
    ("Fall in wedge formation.", None, [["menu", "2", "4"]]),
    ("Get behind me.", None, [["menu", "2", "1"]]),
    ("Blue team hold position.", "blue", [["menu", "4"]]),
    ("Stay there.", None, [["menu", "4"]]),
    ("Resume movement.", None, [["menu", "4"]]),
    ("Search the area.", None, [["menu", "6"]]),
    ("Sweep the room.", None, [["menu", "6"]]),
    ("Red secure that evidence.", "red", [["menu", "6"]]),
    ("Red secure the evidence.", "red", [["menu", "6"]]),
    ("Collect the evidence.", None, [["menu", "6"]]),
    ("Cover up that evidence.", None, [["menu", "6"]]),
    ("Grab that evidence.", None, [["menu", "6"]]),
    ("Cover me.", None, [["menu", "3"]]),
    ("Cover the door.", None, [["menu", "7"]]),
    ("Move over there.", None, [["menu", "1"]]),
    ("Move up and cover me.", None, [["menu", "1"]]),
    ("Throw a flashbang.", None, [["menu", "5", "1"]]),
    ("Deploy CS gas.", None, [["menu", "5", "3"]]),
    ("Deploy a shield.", None, [["menu", "5", "6"]]),
    ("Raise your shield.", None, [["menu", "5"]]),
    ("Holster your shield.", None, [["menu", "5"]]),
    ("Put your shield away.", None, [["menu", "5"]]),
    ("Drop a chemlight.", None, [["menu", "5", "5"]]),
    ("Restrain him.", None, [["menu", "1"]]),
    ("Cuff that guy.", None, [["menu", "1"]]),
    ("Turn around.", None, [["menu", "4"]]),
    ("Face the wall.", None, [["menu", "4"]]),
    ("Move him to the exit.", None, [["menu", "5"]]),
    ("Escort them out.", None, [["menu", "5"]]),
    ("Bring him to me.", None, [["menu", "2", "2"]]),
    ("Move him over here.", None, [["menu", "2", "1"]]),
    ("Tell him to stop.", None, [["menu", "2", "3"]]),
    ("Taser him.", None, [["menu", "3", "1"]]),
    ("Pepper spray him.", None, [["menu", "3", "2"]]),
    ("Use the beanbag on him.", None, [["menu", "3", "4"]]),
    ("Focus on the door.", None, [["menu", "2", "3"]]),
    ("Focus on my position.", None, [["menu", "2", "2"]]),
    ("Stop focusing.", None, [["menu", "2", "5"]]),
    ("Swap with alpha.", None, [["menu", "3", "1"]]),
    ("Trade places with charlie.", None, [["menu", "3", "2"]]),
    ("Freeze!", None, [["yell"]]),
    ("Get on the ground!", None, [["yell"]]),
    ("Hands up.", None, [["yell"]]),
    ("Blue team stack up then breach with a kick and a flashbang.", "blue",
     [["menu", "1", "4"], ["menu", "3", "1", "2"]]),
    ("Red team, breach with a kick and a flashbang, then clear it.", "red",
     [["menu", "3", "1", "2"]]),
    ("Deploy CS gas.", None, [["menu", "5", "3"]]),
    ("Deploy CS guess.", None, [["menu", "5", "3"]]),
    ("Put the gun down.", None, [["yell"]]),
    ("Put down the gun, get on the ground.", None, [["yell"]]),
    ("Secure this room.", None, [["menu", "6"]]),
    ("Secure that area.", None, [["menu", "6"]]),
    ("Stack up on the door right here.", None, [["menu", "1", "4"]]),
    ("Stack up on the right side of the door.", None, [["menu", "1", "3"]]),
    ("Everybody come over here.", "gold", [["menu", "1"]]),
    ("Hey let's stack up on the door everybody.", "gold", [["menu", "1", "4"]]),
    ("Come over here.", None, [["menu", "2", "2"]]),
    ("On the ground.", None, [["yell"]]),
    ("The ground.", None, [["yell"]]),
    ("Okay, everybody search and clear this area.", "gold", [["menu", "6"]]),
    ("Search and clear this area.", None, [["menu", "6"]]),
    ("Okay, Blue team, just hold on for a second.", None, []),
    ("Hey y'all moved over there.", "gold", [["menu", "1"]]),
    ("Y'all moving clear here.", "gold", [["menu", "2", "1"]]),
    ("Red team, restrain that guy.", "red", [["menu", "1"]]),
    ("On my command, breach and clear.", None, [["menu", "3", "1", "7"]]),
    ("The drain's up. The drain's up.", None, [["menu", "1", "4"]]),
    ("That was a nice shot.", None, []),
    ("What time is it?", None, []),
    ("Hold on a second.", None, []),
    ("Where is the exit?", None, []),
]


def selftest() -> int:
    failures = 0
    for text, team, actions in SELFTEST_CASES:
        plan = parse(text)
        got = (plan.team, [a.steps for a in plan.actions]) if plan else (None, [])
        want = (team, actions)
        if got != want:
            failures += 1
            print(f"FAIL: {text!r}\n   want {want}\n   got  {got}")
        else:
            print(f"ok: {text!r} -> {plan.describe() if plan else 'no command'}")
    total = len(SELFTEST_CASES)
    print(f"\n{total - failures}/{total} parser cases passed")
    from state_selftest import run_state_selftest
    state_failures = run_state_selftest(load_config(), parse, execute_action_stateful)
    timing_failures = timing_selftest()
    return 1 if (failures or state_failures or timing_failures) else 0


def timing_selftest() -> int:
    """Check that the key gap follows the measured game reaction time."""
    timing_cfg = load_config().get("timing", {})
    checks = [
        ("no measurement yet -> fixed gap", None, 130.0),
        ("fast game (round trip 45 ms) -> small gap", 45.0, 60.0),
        ("slow game (round trip 105 ms) -> big gap", 105.0, 220.0),
    ]
    failures = 0
    for label, roundtrip, want in checks:
        clock = GameTiming({"timing": {**timing_cfg, "between_keys_ms": 130}})
        if roundtrip is not None:
            clock.observe(roundtrip)
        got = round(clock.gap_ms(), 1)
        if abs(got - want) > 0.01:
            failures += 1
            print(f"FAIL timing: {label}: want {want}, got {got}")
    print(f"{len(checks) - failures}/{len(checks)} adaptive timing checks passed")
    return failures


# --- Command line ------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Natural-speech voice commands for Ready or Not.",
        epilog="Tip: look at the door, ground, or person before you speak. "
               "The game menu changes with what you look at.")
    p.add_argument("--config", default=str(CONFIG_PATH), help="Path to config.json")
    p.add_argument("--device", help="Microphone name or device number (default: from game settings)")
    p.add_argument("--model", help="Whisper model name, e.g. base.en, small.en, base")
    p.add_argument("--list-devices", action="store_true", help="List input devices and exit")
    p.add_argument("--mic-test", action="store_true", help="Show microphone levels for a few seconds")
    p.add_argument("--seconds", type=float, default=3.0, help="Seconds for --mic-test")
    p.add_argument("--dry-run", action="store_true", help="Listen and print commands, but send no keys")
    p.add_argument("--blind", action="store_true",
                   help="Do not read the game menu state; send fixed keys like before")
    p.add_argument("--state-check", nargs="?", const=5.0, type=float, metavar="SECONDS",
                   help="Check the game menu state reader against the running game")
    p.add_argument("--verbose", action="store_true", help="Print the game menu page for each command")
    p.add_argument("--test", metavar="TEXT", help="Parse one sentence and print its key steps")
    p.add_argument("--simulate-wav", metavar="FILE", help="Run speech detection and recognition on a WAV file")
    p.add_argument("--send", action="store_true", help="With --simulate-wav: really send the keys")
    p.add_argument("--selftest", action="store_true", help="Run built-in parser checks and exit")
    return p


def main(argv=None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.list_devices:
        list_devices()
        return 0
    if args.selftest:
        return selftest()
    if args.state_check is not None:
        from game_state import state_check
        return state_check(args.state_check,
                           (cfg.get("state_reader", {}) or {}).get("process_pattern") or None)
    if args.test:
        plan = parse(args.test)
        print(f'Heard: "{args.test}"')
        print("  Plan: " + (plan.describe() if plan else "none (no command matched)"))
        return 0
    if args.mic_test:
        return mic_test(cfg, args)
    if args.simulate_wav:
        return simulate_wav(cfg, args)

    try:
        return run_listen(cfg, args)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
