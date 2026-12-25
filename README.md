# Dastaras AI

A flood-response application for relief organisations that finds the villages nobody has heard from.
HackX Round 1, Team 24, Runtime Terrors.

## Run it

Python 3.10 or newer, no packages to install.

```
cd app
python app.py            # this computer and the same network
python app.py --public   # also gives a temporary public link for phones
```

Open http://localhost:3000. Run the tests with `python -m unittest`.

Each person who runs it gets their own data, dashboard password (`app/dashboard_password.txt`,
created on first run) and volunteer code (printed at start).

AI reading is optional: put your own Gemini key, alone, in `app/gemini_key.txt`. Never commit it.
Without a key, fixed keyword rules read the messages.

## Folders

| Folder | Contents |
|---|---|
| `app/` | The application. Details, demo steps and what is real or simulated are in `app/README.md` |
| `demo/` | 99-second demo video (captions, no sound) |
| `pitch/` | Presentation slides |

Prototype with invented villages. Not ready for real emergencies.
