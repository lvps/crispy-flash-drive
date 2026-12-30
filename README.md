# Crispy Flash Drive

Bake GNU/Linux distros (or any other iso file) on USB flash drives. A
kind of [Freedom Toaster](https://en.wikipedia.org/wiki/Freedom_Toaster).

## Installation

Requires Python 3 and Linux (it uses `sendfile(2)` and QtDBus).

With [uv](https://docs.astral.sh/uv/):

```sh
uv venv
source .venv/bin/activate
uv pip install -r requirements.txt
```

With pip:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```sh
cris.py [path/to/distros.json]
```

See `distros-example.json` for an example configuration.

Pass `-k`/`--kiosk` to ignore attempts to close the window.
