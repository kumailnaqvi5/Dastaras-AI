# Dastaras AI (Python prototype)

Finds flooded villages that were asked "are you safe?" and did not answer.
Python 3.10 or newer. No packages. An API key is optional.

```
python app.py            # this computer and the same network
python app.py --public   # phone pages also work on mobile data (needs internet)
```

Open http://localhost:3000. Tests: `python -m unittest`.

| Screen | Where | Who |
|---|---|---|
| Start page: choose your role | `/start` (public link: `/`) | Anyone with the link |
| Home: problem and how it works | `/` | Laptop only |
| Dashboard: map, priorities, village records, CSV report | `/app` | Laptop, or the link with the password |
| Village reply | `/reply` | Any phone with the link |
| Volunteer voice/text reports and tasks (needs the 4-digit code) | `/volunteer` | Any phone with the link |

## Demo (about 2 minutes)
1. Home page: state the problem. Open the dashboard.
2. **Send village check-ins**. A judge scans the QR code and replies. The villager page also accepts a typed message or voice note before any check-in is sent, and lets them report that a nearby village may be in danger. The dashboard shows a 0-100 urgency score, an aid log, and holds family counts that do not add up until the coordinator decides.
3. **Inbox view**: "it looks complete". **End reply window now**, then **Dastaras view**.
4. Approve the check for Kot Sabzal.
5. A teammate opens `/volunteer`, enters the code and reports what they found.
6. Click the village to show its record.

## Real and simulated
Real: phone replies, volunteer reports, silent-village rule, priority ranking, approvals,
village records, CSV download, removal of phone numbers and CNICs.
Simulated or not built: SMS, WhatsApp and missed calls; villages, flood area and past aid;
other villages' replies. AI reading is used only when a key is set; otherwise keyword rules read the messages.

## Turn on AI
1. Create a key at https://aistudio.google.com/apikey.
2. Save it, alone, in a file named `gemini_key.txt` in this folder. Do not share or upload that file.
3. Restart. The terminal should say `AI reading: on`.

The model is `gemini-3.5-flash-lite`; set `GEMINI_MODEL` to change it. If it is busy, `gemini-3.6-flash` and then `gemini-3.8-flash` are tried. 
Silent-village detection and ranking stay as fixed rules. A person approves every dispatch.
Voice notes are sent to Google as recorded, so use only made-up details. Free-tier data may be used to improve Google's products.

Not ready for real emergencies. `--public` uses localhost.run, an outside service; send only made-up data.

## Dashboard password
On the public link the dashboard asks for a user name (anything) and a password. The password is in
`dashboard_password.txt`, created on first run. Keep it private; delete the file to get a new one.
