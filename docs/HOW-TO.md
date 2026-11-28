# homenet how-to

homenet shows who's home and how your Wi-Fi is doing, on a web page served by your Windows PC. An Android phone can feed it Wi-Fi readings from anywhere in the house, even when the PC is out of reach.

## At a glance

```mermaid
flowchart LR
    phone["<b>Android phone</b><br/>phone.py in Termux<br/>a reading every 3 s,<br/>nearby networks every 30 s<br/><i>saves them while the PC is away</i>"]
    pc["<b>PC: homenet web --lan</b><br/>live monitor + phone feed<br/>serves the page on port 8765<br/>writes logs and surveys"]
    page["<b>Web page</b><br/>on the PC or the phone"]
    data["<b>Data folder</b><br/>CSV logs and reports"]
    phone -- Wi-Fi --> pc
    pc --> page
    pc --> data
```

The PC does the work and keeps the data; the phone only measures and sends, and the page shows both.

## Start homenet on the PC

Run homenet from a **normal** PowerShell window, with `--lan` so the phone can reach it:

```powershell
cd <the homenet folder>
.venv\Scripts\python.exe -m homenet web --lan
```

1. Leave the window open: closing it (or Ctrl+C) stops the page, the live monitor and the phone feed. Who's home keeps updating anyway, from the scheduled check every 5 minutes.
2. Open `http://127.0.0.1:8765` in a browser on the PC.
3. To restart, press Ctrl+C, wait for the PowerShell prompt, and run the command again.

Use an **Administrator** window only for packet capture, and then start it with `web --admin` instead. A copy started as administrator can't be stopped from a normal window, and a second copy refuses to start while the first holds port 8765.

The first time with `--lan`, Windows Firewall asks whether Python may use the network: allow **Private networks** only.

## The web page

The live tabs refresh every 3 seconds. The same page works in the phone's browser.

| Tab | What it shows |
| --- | --- |
| Who's home | Each person Home or Away and since when, your named devices, unknown devices |
| Wi-Fi | Your PC's link (signal, band, channel, speed, access point), channel advice, nearby networks, and the **Phone** card when the phone is sending |
| Bluetooth | Paired devices and Bluetooth LE gadgets heard in the last 30 seconds |
| Network health | Router and internet latency and loss, with a verdict |
| Events | Weak signal, roaming, disconnects, packet loss |
| Survey | The room-by-room survey and its reports |
| Tools | Snapshot, CSV recording, packet capture, the phone link and key, saved files |

## Set up the phone (once)

These steps are for an Android phone. iPhones can open the page but can't send Wi-Fi readings.

1. Install **Termux**, **Termux:API** and **Termux:Widget** from F-Droid or GitHub, all from the same place (the Play Store versions are outdated).
2. Give **Termux:API** the Location permission set to **Allow all the time**, and keep Location on. Without "all the time", Android hides the network name, access point and nearby networks whenever Termux isn't on screen.
3. On the PC, start homenet with `--lan` and open the **Tools** tab. Its **Open on your phone** card shows a link like `http://192.168.1.50:8765/k/XXXXX-XXXXX`. Open that link once in the phone's browser.
4. In Termux on the phone, run (with your PC's address from the link):

   ```bash
   pkg install python termux-api
   curl -O http://192.168.1.50:8765/phone.py
   python phone.py --shortcuts
   ```

5. When asked, type the same link with the key. It's saved in `~/.homenet-phone.json`.
6. Open the **Termux:Widget** app and tap **Create shortcuts**. Then touch and hold the **Termux:Widget** icon and drag **homenet survey**, **homenet stop**, **homenet page** and **homenet room** onto your home screen.

Keep the key private. `python -m homenet phone key --new` on the PC replaces it; then run `python phone.py --reset` on the phone and type the new link.

## Everyday use: the phone buttons

One tap starts or stops the phone feed; you never need to type in Termux.

| Button | What it does |
| --- | --- |
| homenet survey (green) | Stops any copy already running, gets the newest `phone.py` from the PC, then sends a reading every 3 seconds and the networks it hears every 30 seconds. Keeps going with the screen off |
| homenet stop (red) | Stops the feed, lets the phone sleep, and shows a "Phone feed stopped" notification |
| homenet page (blue) | Opens the homenet page in Chrome, using the link with the key, so Chrome is always let in |
| homenet room (purple) | Surveys the room you're in: pick it from today's rooms or type a new name, stay put about 30 seconds, and a notification shows the result. Starts the feed first if it isn't running |

While the feed runs, the Wi-Fi tab's **Phone** card shows the phone's network, signal, band, channel and speed, plus the networks it hears.

**Out of reach is fine.** If the phone can't reach the PC (outside, out of Wi-Fi range, PC asleep, homenet closed), it keeps taking readings and saves them on the phone, up to about two days' worth. It sends them as soon as it can reach the PC again.

Tap **homenet stop** when you're done: the feed keeps the phone awake and uses some battery.

Swiping Termux away in the recent-apps screen, or restarting the phone, also stops the feed. Tap **homenet survey** to start it again.

## Survey rooms

The survey finds Wi-Fi dead spots room by room. Measure with a laptop, or carry the phone with the feed running.

**Quickest, with the phone:** in each room, tap **homenet room**, pick or type the room's name, and keep the screen on while it records (about 30 seconds). A notification shows the room's signal and verdict. Then ask for the report on the Survey tab.

**From the Survey tab:**

1. Tap **homenet survey** on the phone (skip this when measuring with the laptop).
2. Open the **Survey** tab, on the phone's page or the PC. Choose **Measure with the phone** or this PC.
3. Go to the first room and stand where you'd normally use it. Type the room's name, for example `Kitchen`, and press **Start room**.
4. Stay still for about 30 seconds. Recording pauses by itself when the room is done.
5. Repeat in each room, including the garden or garage.
6. Press **Write report**. It lists rooms strongest first, with a verdict and a **What to do** box.

**Heat map on your floor plan.** Under **Floor plan** on the Survey tab, add a picture of each floor (a photo of a drawing works; PNG or JPEG, up to 8 MB). Pick a recorded room and tap where it is on the plan; its dot takes the colour of its signal. **Write report** then draws a heat map on each floor plan, blending the rooms' signal and fading out where nothing was measured. Room positions carry over to the next day's survey, so you place each room once.

Keep the phone's screen on while a room records: with the screen off, Android can repeat an old reading. homenet notices this, pauses the room until the screen is back on, and marks rooms whose signal never changed as "may be stale".

Re-using a room name adds readings to it, and a survey continues all day. Pings and loss come from the PC, so they're blank for rooms the phone measured. A phone and a PC can read a few dB apart, so compare rooms measured by the same device.

## Where your data goes

Everything stays on your PC and phone; nothing is uploaded. On the PC it's all in the data folder, `%USERPROFILE%\.homenet`.

| What | Where | Notes |
| --- | --- | --- |
| Phone readings | `phone\phone_<date>.csv` | One row per reading: time, network, access point, signal (dBm), band, channel, speed. The **how** column says `live` or `saved on phone` |
| Networks the phone heard | `phone\phone_networks_<date>.csv` | One row per access point in each scan, every 30 seconds |
| Room surveys | `surveys\` | One survey per day, plus its reports |
| Floor plans | `floorplans\` | The pictures you added, shared by every survey |
| Snapshots, CSV recordings, captures | `captures\` | Made from the Tools tab |
| Who's home | `state.json`, `events.log` | Written by the scheduled check |
| Phone access key | `phone-key.txt` | Shown only on the PC |
| Readings waiting on the phone | `~/.homenet-phone-backlog.jsonl` (in Termux) | Emptied as they reach the PC |

The CSV files open in Excel.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "homenet is already open" when starting it | Another copy holds port 8765. Close its window; if it's an Administrator window, close it from there |
| A restart didn't take (old behaviour continues) | The old copy is still running: close its window, then start homenet again from a normal PowerShell window |
| The phone card shows no network name, access point or nearby networks | Give Termux:API Location **Allow all the time**, and turn Location on |
| The phone says "can't reach the PC" | Check the phone is on the home Wi-Fi and homenet runs with `--lan`. It keeps saving readings meanwhile. If the PC's address changed, run `python -m homenet phone key` on the PC and `python phone.py --reset` on the phone |
| "Wrong access key" | The key was replaced. Run `python phone.py --reset` and type the new link |
| Tapping homenet survey does nothing | Allow Termux to **Appear on top** in Android's app settings |
| The buttons are missing from the touch-and-hold menu | Open the Termux:Widget app and tap **Create shortcuts** |
| The phone page shows "needs the access key" | Open it with the **homenet page** button, or open the key link from the Tools tab once in the phone's browser. If the button still shows it, tap **homenet survey** once: it updates the buttons |
| The phone card stopped updating | Termux was swiped away or the phone restarted. Tap **homenet survey** again; readings saved meanwhile are sent then |
| Packet capture is greyed out | Start homenet with `web --admin` and approve the Windows prompt |
| Installing a Termux app over USB fails on a Samsung phone | Samsung Auto Blocker blocks it. Turn it off for the install, then back on |
