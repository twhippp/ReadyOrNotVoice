# ReadyOrNotVoice

Speak squad commands for Ready or Not. The app hears your microphone, turns your
words into a command, and sends the normal in-game command-menu keys to the game.

It is a small external tool for Windows. It does not change the game files.
It only sends keys while Ready or Not is the active window.

## How it works

1. The microphone records your voice.
2. A local speech model (Whisper `tiny.en`) turns your speech into text. There is
   no cloud service and no API key.
3. A rule-based parser turns the text into one or more commands. Examples:
   "Red team, breach with a kick and a flashbang" or "Gold, fall in on me".
4. The app reads the real command menu from the game, so it knows what is on
   screen: a door, the ground, or a person.
5. The app sends the same keys that the menu uses, in the right order. If the
   menu does not offer an option, the app closes the menu and tells you.

Look at the door, the ground, or the person before you speak. The game menu
changes with what you look at.

The in-game commander voice (Judge) can be muted with the game's own `VO_MOD`
folder. Other voices (teammates, suspects, civilians, TOC) stay on.

## Requirements

- Windows 10 or 11
- Ready or Not (single-player)
- Python 3.10 or newer
- A microphone
- No GPU is needed

## Install

Open a terminal in this folder and run:

```
pip install -r requirements.txt
```

The first start downloads the `tiny.en` speech model. Later starts use the
local copy.

## Use

1. Start Ready or Not.
2. Run `run-voice-commander.bat`.
3. Look at what you want to command, then speak.

Optional: run `mute-commander.bat` once to mute the commander voice. Run
`unmute-commander.bat` to turn it back on. Edit the game path inside those two
files if your game is installed in a different place.

## Things you can say

You can name a team at the start: "Blue team, ...", "Red team, ...",
"Gold team, ...". If you name no team, the app sends no team key.

- Stack up: "stack up on the left side of the door", "stack up right with Blue".
- Open or clear: "open the door", "clear it", "clear with a flashbang",
  "clear with CS gas", "pick the lock".
- Breach: "kick the door down", "breach with a shotgun", "breach with C2",
  "breach with the RAM", "on my go".
- Scan: "slice the pie", "peek the door", "scan the door".
- Door tools: "mirror under the door", "wedge the door", "disarm the trap".
- Ground: "move up", "fall in on me", "single file", "cover me",
  "hold position", "resume".
- Throwables and tools: "deploy a flashbang", "stinger", "CS gas", "9-bang",
  "chemlight", "shield".
- Search: "search the area", "collect the evidence".
- People: "restrain him", "turn around", "move to the exit", "hands up",
  "get on the ground".
- Officers: "swap with Alpha", "focus on the door", "search this room".

Natural speech works. The parser ignores filler words like "please", "can you"
or "go ahead and".

## Command-line options

```
python voice_commander.py --list-devices     list microphones
python voice_commander.py --mic-test         show microphone levels
python voice_commander.py --dry-run          listen and print commands, send no keys
python voice_commander.py --test "TEXT"      parse one sentence and show the keys
python voice_commander.py --state-check 10   check the menu reader against the game
python voice_commander.py --verbose          print the game menu page for each command
python voice_commander.py --selftest         run the built-in checks
python voice_commander.py --model base.en    use another speech model for this run
python voice_commander.py --blind            do not read the menu, send fixed keys
```

`run-voice-commander.bat` passes extra arguments to the script:
`run-voice-commander.bat --dry-run`.

## Configuration

`config.json` holds the settings:

- `whisper.model`: speech model. Default is `tiny.en`. Larger models such as
  `base.en` can be more accurate but add delay.
- `whisper.cpu_threads`: number of CPU threads for the speech model.
- `audio`: voice detection thresholds and timing.
- `state_reader`: menu reader settings. `early_open` is off by default.
- `keys`: the keys the app sends (menu open is the middle mouse button, team
  keys are F5, F6 and F7).
- `timing`: key press time and the gap between keys.

## Files

| File | Purpose |
| --- | --- |
| `voice_commander.py` | Main app: microphone, speech model, key sending |
| `parser.py` | Turns spoken text into commands |
| `menus.py` | Rules for what each command menu offers |
| `state_map.json` | Menu names and page layout of the game |
| `game_state.py` | Read-only reader of the game command menu |
| `win_input.py` | Sends keys with the Windows SendInput call |
| `config.json` | Settings |
| `state_selftest.py` | Self-tests for the menu rules |
| `run-voice-commander.bat` | Starts the app |
| `mute-commander.bat` | Mutes the in-game commander voice |
| `unmute-commander.bat` | Turns the commander voice back on |
| `requirements.txt` | Python packages |

## Limits

- Single-player only.
- The app sends no keys when Ready or Not is not the active window.
- If a command is not valid on the menu on screen, the app skips it and closes
  the menu. Look at the right thing before you speak.
- Queued orders such as "hold command" are not supported.
- Muting the commander voice uses the game's official `VO_MOD` feature. Other
  lines that wait for a missing commander line may also not play.

## Credits

The menu reader is a Python port of the reader from the MIT-licensed
[VoiceReady](https://github.com/Samukashvili/VoiceReady) project. See
`VOICEREADY-LICENSE.txt`.
