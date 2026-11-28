# homenet

One tool for your home network, with a web page at `http://127.0.0.1:8765`:

- **Who's home.** Which of your household's phones, laptops and gadgets are here right now, and **unknown devices that keep turning up** on your network.
- **Live Wi-Fi and Bluetooth.** Your Wi-Fi link and signal, nearby networks, crowded channels and the clearest one, saved profiles, paired Bluetooth devices and nearby Bluetooth LE gadgets.
- **Network health.** Pings to your router and the internet every second, with a plain answer to *is it my Wi-Fi or my internet provider?*
- **Room-by-room survey.** Walk around the house and get a report of which rooms have weak Wi-Fi and what to do about it.
- **Tools.** Snapshots, CSV recording, raw Bluetooth advert recording, and packet capture for Wireshark.

It only **looks**. It never changes your Wi-Fi, router or Bluetooth settings, and everything stays on your PC.

New here? The [how-to](docs/HOW-TO.md) walks through starting it, setting up an Android phone, the room survey and fixing common problems.

homenet joins two earlier tools: **home-presence** (who's home) and **rfmon** (the live radio monitor, which had a terminal dashboard). Old settings, data and the scheduled task carry over by themselves; see [Coming from home-presence or rfmon](#coming-from-home-presence-or-rfmon).

## Install

Windows 10/11 with Python 3.10 or newer. From a copy of this repository (`git clone https://github.com/paulhale70/homenet`):

```
cd homenet
python -m venv .venv
.venv\Scripts\activate
pip install -e .[ble,dev]     # [ble] adds Bluetooth LE (bleak); [dev] adds the tests
```

Or, without the source: download `homenet-<version>-py3-none-any.whl` from [Releases](https://github.com/paulhale70/homenet/releases) and run `pip install "homenet-<version>-py3-none-any.whl[ble]"` in a new virtual environment.

Without `[ble]` it still works, without the Bluetooth LE parts.

**Turn on Location.** Windows only lists nearby Wi-Fi networks for apps when Location is on: Settings > Privacy & security > Location, turn on **Location services** and **Let desktop apps access your location**.

Run it as `python -m homenet ...` with the `.venv` active, or as `.venv\Scripts\python -m homenet ...` from the project folder. pip also creates a `homenet` command, but Windows app control (Device Guard) can block programs like that, so `python -m` is the dependable way.

## Quick start

```
python -m homenet scan --pick       # check once, list what's on the network, and name your devices
python -m homenet autorun install   # check who's home every 5 minutes in the background, with notifications
python -m homenet web --open        # the web page: who's home plus the live monitor
python -m homenet web --admin       # the same, as administrator, so packet capture works (asks first)
```

In the Tool Launcher: **homenet - dashboard**, **homenet - dashboard (admin, capture)**, **homenet - name devices** and **homenet - unknown devices**.

## The web page

`python -m homenet web` serves the page and runs the live monitor while it's open. Closing the window (or Ctrl+C) stops both. Who's home keeps updating without it, from the scheduled check.

| Tab | What it shows |
|---|---|
| **Who's home** | Each person Home or Away and since when, your named devices, and unknown devices (flagged ones first) |
| **Wi-Fi** | Your link: network, signal (dBm), band and channel, speed, access point, and a signal graph. Your own access points grouped by device, with band advice and a log of every switch. Then channel advice, channel usage, every nearby access point, and your saved Wi-Fi profiles |
| **Bluetooth** | Paired devices (connected or idle, last connected), and Bluetooth LE gadgets heard in the last 30 seconds, yours first |
| **Network health** | Router and internet latency and loss over the last minute, the verdict, and whether homenet's own Wi-Fi scans cause spikes (with Normal / Quiet / Paused scanning) |
| **Events** | Weak signal, signal recovered, roaming between access points, network changes, disconnects, packet loss |
| **Survey** | The room-by-room survey and its reports |
| **Tools** | Snapshot, CSV recording, Bluetooth LE advert recording, packet capture with a report per capture, and the saved files |

The live tabs refresh every 3 seconds.

### Reading the numbers

**Signal** (closer to zero is stronger: -55 beats -75):

| Signal | What it's like |
|---|---|
| -30 to -60 dBm | Excellent: everything works |
| -60 to -70 dBm | Good: fine for video calls and streaming |
| -70 to -80 dBm | Weak: video may stutter, downloads slow down |
| below -80 dBm | Very weak: expect dropouts |

**Network health verdict:**

| It says | What it means | What to try |
|---|---|---|
| **OK** | Router and internet both answer normally | Nothing |
| **Wi-Fi / local link problem** | Even your own router is slow (over 50 ms) or dropping pings (10%+) | Move closer to the router, or move the router somewhere central and higher up |
| **Internet / provider problem** | The router is fine; the problem is past it | Restart the router; if it keeps happening, contact your provider |

"Loss" is the share of pings that got no answer; 0% is perfect. Some routers answer pings slowly on purpose, so a router average a little above the internet's is normal.

**Channels.** Networks share channels like lanes on a road. *Channel usage* shows how many access points are on each channel (yours outlined): green clear, amber shared, red busy. *Clearest channels* gives an interference score per channel (lower is quieter), weighted by signal, counting 2.4 GHz overlap and 5 GHz neighbours in the same 80 MHz block, and ignoring your own network. If another channel is clearly better, it says so. You change channels in your router's settings; it's an optimisation, not a fault. "DFS" channels are fine but can briefly pause Wi-Fi when the router has to move off them.

**Your access points.** Many homes have more than one access point under one network name: a router plus mesh points or an extender, each with a 2.4, 5 and maybe 6 GHz radio. homenet groups your network's radios by the device they probably belong to (radios of one device get addresses derived from one base address), shows which one you're on, and lists hidden networks those devices also broadcast (usually the links between mesh points). It says so when another band on the same device is 8 dB or more stronger while your signal is weak, or when another device is 10 dB stronger on your band and Windows hasn't moved to it. It never suggests 2.4 GHz, which is slow and crowded. Below that is a log of every time this PC moved to another access point while the page was open.

**Wi-Fi scans and latency.** To keep the nearby list fresh, homenet asks Windows to scan every refresh. While scanning, the radio briefly listens on other channels, which can delay your own traffic by tens of milliseconds. Network health marks the seconds a scan was running (blue ticks above the bars) and compares router pings during scans with the rest. **Quiet** scans once every 30 seconds, **Paused** stops homenet's scans (Windows still scans on its own now and then). Use Quiet or Paused for calls and games; `HOMENET_SCAN_MODE` sets the starting mode.

**Saved profiles** are networks this PC remembers: connected, in range (with signal) or out of range.

**Bluetooth.** A signal only appears for devices that broadcast one; many connected devices (a mouse, say) don't, and that's normal. Nameless Bluetooth LE devices are labelled with the maker they advertise (like `<Apple>`), or the maker of their address when it isn't random. Phones change their Bluetooth address every few minutes for privacy, so one phone can appear more than once. Devices you've named in homenet show your name and the person, at the top.

**Events** fire on: signal below the weak-signal level (`HOMENET_ALERT_DBM`, default -75) twice in a row, and back 3 dB above it; roaming to another access point; switching network; disconnecting or connecting; 30%+ packet loss to the router or internet over 10 seconds, and back to 0%. They're also appended to `events.log` in the data folder. Set `HOMENET_EVENT_TOASTS=true` for a Windows notification per event.

### Room-by-room survey

Use it on a laptop to find Wi-Fi dead spots, or carry an Android phone instead (see [Using your phone](#using-your-phone)): pick **Measure with the phone** next to the room name.

1. Open the **Survey** tab and carry the laptop to the first room. Stand or sit where you'd normally use it.
2. Type the room's name (for example `Kitchen`) and press **Start room**.
3. **Stay still for about 30 seconds** (10 readings). The bar fills, and recording pauses by itself when the room is done, so walking around doesn't spoil the readings.
4. Walk to the next room and repeat. Do as many as you like, including the garden or garage.
5. Press **Write report**. The report lists rooms strongest first with a verdict, speed, ping and loss, and a **What to do** box in plain words. Open it from the Reports list.

Typing a room name you've already used adds more readings to it. **Pause / resume** takes a break. Readings are saved after each one, to `surveys\survey_<date>.json` in the data folder, so closing the page loses nothing and coming back later the same day adds to the same survey; a new day starts a fresh one. If homenet stops with rooms recorded, the report is written then too. `python -m homenet survey report <file.json>` rewrites a report from a saved survey.

### Saving things

All of these go in `captures\` in the data folder (**Open the folder** on the Tools tab).

- **Save snapshot**: everything on the live tabs right now, as `snapshot_<time>.json`, plus a readable `.txt` summary. From a command line or Task Scheduler: `python -m homenet snapshot`.
- **Record to CSV**: every refresh appended to `homenet_<date>.csv` (Wi-Fi link, nearby networks, paired and nearby Bluetooth, pings and events, one row each), which opens in Excel.
- **Record Bluetooth LE adverts**: every raw advertisement as one JSON object per line (`ble_<time>.jsonl`): time, address, name, signal, TX power, manufacturer data (hex, with the company when known), service UUIDs and service data.
- **Packet capture**: this PC's own traffic, saved as `capture_<time>.pcapng` for Wireshark (see below).

### Packet capture

Capture uses Windows' built-in `pktmon` and needs administrator rights. Start homenet with `python -m homenet web --admin` (or the launcher's admin row): it asks Windows to restart itself as administrator, and the UAC prompt appears. Then use **Start capture** and **Stop and save** on the Tools tab. The raw trace is capped at 512 MB, and converting it to `.pcapng` takes a few seconds when you stop.

**Capture reports.** When a capture stops, homenet fixes two pktmon quirks in the file and then analyses it (no administrator needed for this part, and the **Analyse** button does the same for older captures):

- On Wi-Fi, pktmon saves Wi-Fi (802.11) frames but labels the file as Ethernet, so Wireshark shows garbage. homenet relabels it.
- pktmon records each packet at several points inside Windows, so most appear two or three times a few microseconds apart, and Wireshark reports them as retransmissions. homenet keeps one copy.

The report, shown on the Tools tab and saved as `capture_<time>.report.json`, covers: packets, size and rate; real retransmissions (the same data sent again more than 10 ms later; keep-alives don't count); how long new connections took to open; the share of frames from your router that needed a Wi-Fi retry; what kind of traffic it was; the busiest servers; and the sites looked up or visited (from DNS and the site name browsers send when opening a secure connection; encrypted DNS and QUIC hide some). Plain-English findings come first, worst first. If Wireshark is installed, its own retransmission and round-trip counts are added as a cross-check, and **Open in Wireshark** opens the file.

It captures only **this PC's own traffic**. A normal Wi-Fi card can't do monitor mode on Windows, so other devices' traffic and 802.11 management frames need a monitor-mode USB adapter (RTL8812AU / MT7612U), ideally on Linux. Bluetooth LE connection traffic needs an nRF52840 dongle with nRF Sniffer; classic Bluetooth needs an Ubertooth.

**Capture safety.** While capturing, homenet keeps a marker at `%TEMP%\homenet_capture.json`. Closing the window, logging off or shutting down stops `pktmon` straight away; stopping homenet normally stops and converts the capture. If homenet was killed outright, the next start (as administrator) stops the leftover session and converts the trace, to `<name>_recovered_<time>.pcapng` if the name is taken. It won't start while another `pktmon` session is running. A leftover `rfmon_capture.json` from rfmon is recovered the same way.

Only capture traffic on networks and devices you own; recording other people's traffic can break wiretap laws. Capture files contain private network data.

## Using your phone

homenet itself runs on the Windows PC; your phone can open its page over the home Wi-Fi, and an Android phone can also be the thing that measures Wi-Fi in the room survey. iPhones can open the page but can't send Wi-Fi readings (iOS doesn't let apps read them).

### Open the page on your phone

1. Start homenet with LAN access: `python -m homenet web --lan` (add `--admin` for packet capture too), or set `HOMENET_LAN=true` in the settings file so the launcher rows use it.
2. The first time, **Windows Firewall asks whether Python may use the network. Allow Private networks only** (not Public), so it's never reachable on café or hotel Wi-Fi.
3. The window and the Tools tab's **Open on your phone** card show a link like `http://192.168.1.50:8765/k/ABCDE-FGHJK`. Type it into the phone's browser once (same Wi-Fi). It sets a cookie, so afterwards plain `http://192.168.1.50:8765` works; add it to the home screen if you like.

Everything works from the phone, including the buttons; packet capture still captures the PC's traffic. `python -m homenet phone key` shows the link again, and `python -m homenet phone key --new` makes a new key (restart homenet afterwards; phones then need the new link).

**Safety.** Without `--lan`, nothing changes: the page only listens on this PC. With it, other devices on your network get a "needs the access key" page until they've opened the link; ten wrong keys in a minute locks that device out for a minute. The key lives in `phone-key.txt` in the data folder and is only shown on the PC itself. The connection is plain HTTP, so someone already on your Wi-Fi who can watch its traffic could copy the cookie: use it on your own home network, not a shared one.

### Survey with an Android phone (Termux)

The browser can't read the phone's Wi-Fi signal, so a small script sends it to the PC. It runs in [Termux](https://termux.dev), a free Linux terminal app for Android, with its **Termux:API** add-on. Install both from F-Droid or GitHub (the Play Store versions are outdated; get both from the same place).

1. In Android's settings, give **Termux:API** the **Location** permission and keep Location on. Android hides the network name and access point from apps without it.
2. On the PC, start `python -m homenet web --lan`.
3. In Termux on the phone:
   ```
   pkg install python termux-api
   curl -O http://192.168.1.50:8765/phone.py
   termux-wake-lock
   python phone.py
   ```
   (use your PC's address from the link). It asks for the link with the key once and saves it in `~/.homenet-phone.json`; `python phone.py --reset` asks again. `termux-wake-lock` keeps it running with the screen off.
4. The Wi-Fi tab now shows a **Phone** card: the phone's network, signal, band and channel, link speed, and the networks it hears (Android allows only about four Wi-Fi scans every two minutes, so that list updates every 30 seconds).
5. On the Survey tab (from the phone's browser, or the PC), choose **Measure with the phone**, type the room and press **Start room**. Readings come from the phone; the report's **Measured by** column says which device measured each room.

**Every phone reading is kept on the PC**, in the data folder's `phone\` folder: `phone_<date>.csv` has one row per reading (time, network, access point, signal in dBm, band, channel, link speed, address, how many networks it heard) and `phone_networks_<date>.csv` one row per access point in each scan. The **how** column says `live` or `saved on phone`.

**Out of reach is fine.** When the phone can't reach the PC (outside, out of Wi-Fi range, PC asleep, homenet closed), `phone.py` keeps taking readings every 3 seconds and saves them on the phone (`~/.homenet-phone-backlog.jsonl`, up to about two days' worth; the oldest go first after that). It tries the PC again every 30 seconds, and once it gets through it sends what it saved, a batch at a time, alongside the live readings. They go into the log under the time they were taken, but never into the live view or a room survey. Readings older than 30 days are refused, and a batch that's sent twice is only logged once.

Notes: pings and loss come from the PC, so they're blank for rooms the phone measured. Phones and PCs can read a few dB apart in the same spot, so compare rooms measured by the same device. The script only uses Python's standard library, and only talks to your PC.

### Home-screen buttons on the phone

- **The page as an app icon.** In Chrome on the phone, open homenet, then menu (⋮) → **Add to home screen**. It gets homenet's icon and name. Because the page is plain `http` on your home network, Chrome opens it in a normal tab rather than full screen.
- **Survey buttons.** Install the **Termux:Widget** add-on (from the same place as Termux), then in Termux run `python phone.py --shortcuts`. It makes four buttons, each with its own icon: **homenet survey** (stops a copy that's already running, gets the newest `phone.py` from the PC, then starts sending, with the wake lock on; a newer `phone.py` also updates the buttons), **homenet stop** (stops sending, releases the wake lock and shows a "Phone feed stopped" notification), **homenet page** (opens the page through the link with the key, so the browser is always let in) and **homenet room** (asks for the room's name in a dialog, offering today's rooms, records it with the phone in a terminal that shows the progress, then shows the result in a notification; starts the feed first if needed). Phones set up before **homenet room** existed get it by running `python phone.py --shortcuts` again. To put them on the home screen, open the **Termux:Widget** app and tap **Create shortcuts**, then touch and hold the Termux:Widget icon and drag each homenet button onto the home screen. (Its widgets work too: touch and hold an empty spot → **Widgets** → **Termux:Widget**.) If **homenet survey** does nothing when tapped, allow Termux to **Appear on top** in Android's app settings. Run `--shortcuts` again if the PC's address changes (after `python phone.py --reset`).

## Who's home

```
python -m homenet people
Angela           Home  since 5:42 PM       (Angela's phone)
Paul             Away  since 8:03 AM       (Paul's phone, Paul's watch)
```

Every few minutes homenet checks your own network from the PC:

- **Wi-Fi and wired devices.** It reads the PC's network neighbour (ARP) table. First it pings each address on your own local network once, a few at a time, so sleeping phones answer. It never touches other networks and never scans ports.
- **Bluetooth LE nearby (optional).** It listens passively for Bluetooth advertisements for about 10 seconds. Nothing is sent to any device.
- **Maker names.** The first half of a MAC address is looked up offline, so you see things like "Apple" or "Sonos". The full list is downloaded once and refreshed monthly (`python -m homenet oui update` does it now). If Wireshark is installed, its built-in list is used whenever it's newer and at least as big, so installing or updating Wireshark updates the makers too, even offline. Optionally, makers the offline list doesn't know can be asked of [maclookup.app](https://maclookup.app/) (off unless you switch it on).

Name your devices:

```
python -m homenet add DA-A1-19-12-34-56 "Paul's phone" --person Paul
python -m homenet add pauls-iphone "Paul's phone" --person Paul     # by hostname (see below)
python -m homenet add C4:7C:8D:12:34:56 "Plant sensor" --ble         # a Bluetooth device
python -m homenet add 3C-22-FB-12-34-56 "Living room TV"             # no person: shown as a device only
```

A device with `--person` makes that person Home while it's here. A person with several devices is Home if any of them is here.

### Home and Away

A device counts as **away only after it hasn't been seen for 15 minutes** (you can change this). Phones put their Wi-Fi to sleep to save battery, and without this delay people would flicker between Home and Away.

`since` is the time they arrived, or the last time one of their devices was seen before they left. A check where the scan itself fails (the network table can't be read, say) is skipped, so a glitch doesn't mark everyone as away.

### Unknown devices

Every device that isn't named is recorded with when it was **first and last seen**, **how many times** and **on how many separate days**. A device seen on **3 or more separate days** (and at least 3 times) is **flagged**, because something that keeps coming back is worth a look. Both numbers can be changed.

```
python -m homenet unknown                         # flagged ones first; numbered
python -m homenet unknown --pick                  # go through them one by one: name, ignore, forget or skip
python -m homenet name 2 "Kitchen speaker"        # name #2 from that list (or use its MAC)
python -m homenet name 3 "Mum's phone" -p Mum
python -m homenet ignore 4                        # the router, a neighbour's printer, ...
python -m homenet ignore 4 --undo
python -m homenet forget 5                        # delete the record entirely
```

In `scan --pick` and `unknown --pick` you choose from the numbered list with numbers and ranges (`1 4 6-8`) or `all`. In `unknown --pick`, just pressing Enter goes through the flagged ones. For each device you see what's known about it (maker, hostname, IP, how often it's been seen). The suggested name comes from its hostname, and the people you've already named are listed so the spelling stays consistent. Each change is saved straight away, so stopping part-way (`q` or Ctrl+C) keeps what you've done.

Expect your router, smart TV and the like to be flagged in the first few days. Name or ignore each one once and the list stays quiet. Bluetooth devices seen on only one day are hidden from the short list, because a lot of them simply pass by; `unknown --all` shows them too.

### Finding your phone's address on this network

Modern phones don't use their real hardware MAC on Wi-Fi. They use a **private address**, which is usually different for each network. That's fine here: you want the address the phone uses **on your home Wi-Fi**. It's easiest to read it off the phone.

**iPhone / iPad** (iOS 14 and later)
1. Settings > Wi-Fi, then tap the (i) next to your home network.
2. **Private Wi-Fi Address** shows the setting. The address shown under it (Wi-Fi Address) is the one to use.
3. Use **Fixed** (iOS 18) or leave it on (older iOS). **Rotating** changes the address every couple of weeks, which breaks MAC tracking for that phone. If you want Rotating, name the phone by hostname instead.

**Android** (Pixel and most others, Android 10 and later)
1. Settings > Network & internet > Internet (or Wi-Fi), then tap the gear next to your home network.
2. **Privacy**: "Use randomized MAC" is the default and works fine. It stays the same for this network.
3. The address is shown at the bottom of the same page, sometimes under **Advanced**.

**Samsung Galaxy**: Settings > Connections > Wi-Fi, gear next to the network, then **MAC address type** ("Randomized MAC" is fine). The address is listed on that page.

Some Android phones have a developer option for "non-persistent" (per-connection) randomization. Leave it off, or name the phone by hostname.

Not sure which entry is your phone? Turn its Wi-Fi off, run `python -m homenet scan --no-ble`, turn Wi-Fi back on, wait a minute and scan again. The new line is your phone.

**Private addresses, explained.** homenet recognizes private addresses by the "locally administered" bit in the first byte. In practice, the second hex digit is 2, 6, A or E (for example `DA-...` or `A6-...`). For those devices it shows **private address** instead of a maker name, because the address is random and says nothing about who made the device.

**Naming by hostname.** `python -m homenet add pauls-iphone "Paul's phone" -p Paul` follows any device whose network name (as your router reports it) matches, whatever MAC it uses. That helps for phones set to rotate their address. It only works if your router hands out names to the PC (most home routers do), and phones don't always send a name. `scan` shows the names it can see.

### Checking in the background

```
python -m homenet autorun install         # Windows checks every 5 minutes, no window
python -m homenet autorun install --every 10
python -m homenet autorun status
python -m homenet autorun remove
python -m homenet run                     # or check every 5 minutes in this window; Ctrl+C to stop
python -m homenet check                   # check once and exit
```

`autorun` adds a Windows Task Scheduler task called "homenet check". It runs `pythonw.exe -m homenet check` while you're logged in, with no window, and logs to `%USERPROFILE%\.homenet\run.log`.

**Notifications.** A Windows toast appears when someone arrives or leaves, when a new unknown device joins the network, and when an unknown device gets flagged. Lots of events at once are rolled into a single toast. The first check after setup is silent, because everything is new. To turn toasts off, set `HOMENET_TOASTS=false` or run with `--no-toasts`. If toasts can't be shown, checks carry on regardless.

`python -m homenet board` shows the who's-home board in the terminal (add `--watch 30` to redraw every 30 seconds).

## Settings

All are optional. Put them in `%USERPROFILE%\.homenet\.env` (`python -m homenet init` creates a commented one) or in a `.env` in the current folder. Real environment variables override both. `python -m homenet status` shows what's in use. Old `HOME_PRESENCE_...` names still work.

| Setting | Default | Meaning |
|---|---|---|
| `HOMENET_HOME` | `%USERPROFILE%\.homenet` | Data folder |
| `HOMENET_AWAY_MINUTES` | 15 | Unseen this long = away. Keep it well above the check interval |
| `HOMENET_UNKNOWN_DAYS` | 3 | Flag unknown devices seen on this many separate days |
| `HOMENET_UNKNOWN_SIGHTINGS` | 3 | ...and at least this many times |
| `HOMENET_EVERY_MINUTES` | 5 | Minutes between checks for `run` and `autorun` |
| `HOMENET_SWEEP` | true | Ping your own local /24 before reading the table |
| `HOMENET_BLE` | true | Bluetooth LE in the who's-home check (if bleak is installed) |
| `HOMENET_BLE_SECONDS` | 10 | How long the check listens |
| `HOMENET_BLE_MIN_RSSI` | -70 | Ignore weaker Bluetooth signals in the check (dBm). Raise to -60 to keep fewer neighbours |
| `HOMENET_TOASTS` | true | Windows notifications for who's-home changes |
| `HOMENET_OUI_DOWNLOAD` | true | Download the full maker list, and again when it's over 30 days old |
| `HOMENET_MACLOOKUP` | false | Ask maclookup.app about makers the offline list doesn't know |
| `HOMENET_MACLOOKUP_KEY` | (none) | Optional maclookup.app API key, for higher limits |
| `HOMENET_PORT` | 8765 | Port for the web page |
| `HOMENET_LAN` | false | Let phones on your network open the page with the access key (same as `web --lan`) |
| `HOMENET_INTERVAL` | 3 | Seconds between live monitor refreshes (at least 1) |
| `HOMENET_PING` | true | Ping the router and an internet host every second |
| `HOMENET_PING_TARGET` | 1.1.1.1 | The internet host to ping |
| `HOMENET_ALERT_DBM` | -75 | Weak-signal event below this |
| `HOMENET_MONITOR_BLE` | true | Keep listening for Bluetooth LE while the page is open |
| `HOMENET_EVENT_TOASTS` | false | A Windows notification for each live monitor event |
| `HOMENET_SCAN_MODE` | normal | Wi-Fi scans when the page starts: `normal` (every refresh), `quiet` (every 30 s) or `paused` |

## Online maker lookup (maclookup.app)

The offline list covers nearly everything, but new or obscure makers can be missing. [maclookup.app](https://maclookup.app/api-v2/documentation) has a free API that fills the gap.

```
python -m homenet oui lookup 70-B3-D5-12-34-56 --online   # one-off: asks maclookup.app and shows country, block type, date
```

To use it automatically in the who's-home check for every device the offline list doesn't know, set `HOMENET_MACLOOKUP=true`. Then:

- Only the **first 6 hex digits** (the maker prefix, e.g. `70B3D5`) are sent, never the full address. Private (randomised) addresses are never sent at all.
- The offline list is always tried first. The service is only asked about misses.
- Every answer, including "not found", is cached in `maclookup-cache.json` in the data folder. Each prefix is asked once; "not found" is re-checked after 30 days.
- At most 25 questions per check. If the service is unreachable, refuses the key or says "too many requests", online lookups pause for 30 minutes and the check carries on.
- No key is needed (the free limit is 10 requests a second). If you have one, set `HOMENET_MACLOOKUP_KEY`.

The live monitor only uses the offline list.

## Privacy and safety

- Everything is stored in the data folder: who's home in `state.json`, plus `events.log`, `captures\`, `surveys\` and `phone\` (the phone's readings, if you use `phone.py`). Nothing is uploaded and there are no accounts.
- The only internet access is the download of the public maker list (Wireshark's copy of the IEEE registry, refreshed when it's over 30 days old and retried at most weekly if you're offline; `HOMENET_OUI_DOWNLOAD=false` turns it off), the maclookup.app lookups if you turn them on, and the live monitor's once-a-second ping to `1.1.1.1` (`HOMENET_PING_TARGET`, or `HOMENET_PING=false`).
- **The web page only listens on this PC** (127.0.0.1), not on your network, unless you start it with `--lan` (see [Using your phone](#using-your-phone): other devices then need the access key). It refuses requests that aren't addressed to localhost, so other web pages can't read it. Buttons that do something (snapshot, recording, survey, capture) need a random code that only the page itself has, and must come from the page's own address, so another website open in your browser can't press them.
- **Your neighbours' Bluetooth devices may show up.** Bluetooth goes through walls. In the who's-home check, only devices at or above the signal threshold are kept; for unnamed ones it keeps a count (first and last seen, number of times, number of days), not a timeline; unnamed Bluetooth devices are forgotten after 14 days away; and signal readings are kept only for devices you've named. The live Bluetooth tab only remembers what it heard in the last 30 seconds, unless you record adverts.
- Neighbours' devices don't appear in the network list unless they're on your Wi-Fi.
- The ping sweep stays inside your PC's own private /24 (for example 192.168.1.1 to .254), and homenet refuses to sweep anything else. It sends one ping per address, eight at a time. No ports are scanned.

## Limitations

- **A phone that's asleep may not answer for a while.** That's why "away" waits 15 minutes. iPhones in particular can go quiet for longer when locked. If someone shows as away while they're home, raise `HOMENET_AWAY_MINUTES` to 20 or 30.
- **Stale table entries aren't trusted.** Windows keeps old neighbour entries for hours, so only entries confirmed recently (Reachable, Delay or Probe) count as "here". That's why the ping sweep is on by default.
- **Only your PC's own network.** A guest Wi-Fi or a separate IoT network won't show up, and neither will devices isolated by your router's "AP/client isolation".
- **Rotating addresses.** If a phone changes its address (iOS "Rotating", Android per-connection randomization), naming it by MAC stops working. Name it by hostname, or switch that network to a fixed private address.
- **Bluetooth addresses mostly rotate too.** Phones, AirTags and most wearables change their Bluetooth address every few minutes, so Bluetooth presence works best for things with a fixed address: some fitness trackers, plant sensors, beacons and older gadgets.
- **The PC must be on and awake.** If the PC sleeps, nobody is seen. People who left while it slept are shown as having left at their last-seen time.
- **Windows in English.** The Wi-Fi tabs read `netsh`'s output, which uses English labels.
- **Grouping access points into devices is a guess** based on how their addresses are derived. It suits most routers and mesh systems; an unusual one may show as more or fewer units than it really has.
- Nearby networks' dBm values are estimated from Windows' signal % (`%/2 - 100`); your own link's is reported directly. Windows doesn't report a signal for connected Bluetooth devices, so paired devices only show one while advertising.
- If the Bluetooth adapter is missing or switched off, Bluetooth is skipped and everything else carries on. `status` shows what's available.
- `arp -a` is used as a fallback if PowerShell's `Get-NetNeighbor` isn't available. It has no "recently confirmed" state, so it's less precise.

## Problems and answers

**The Nearby networks list is empty or only shows my network.** Check that Location is on (see Install). If it is, turn Wi-Fi off and on from the taskbar, or restart the PC.

**The Bluetooth tab says to install bleak.** Run `pip install -e .[ble]` in the project folder.

**"Port 8765 is already in use".** homenet is probably open already (look for its window), or another program has the port. Close it, or use `--port` / `HOMENET_PORT`.

**The phone can't open the page.** Check the phone is on the same Wi-Fi (not mobile data or a guest network), homenet was started with `--lan`, and Windows Firewall allows Python on Private networks (Windows Security > Firewall > Allow an app through firewall). If your network is set to Public in Windows, set it to Private. Some routers' "AP isolation" or guest networks block devices from reaching each other.

**phone.py says "can't reach the PC".** Same checks as above. The PC's address can change after a router restart: run `python -m homenet phone key` for the current link and `python phone.py --reset`.

**Packet capture is greyed out.** Start homenet with `--admin` (or the launcher's admin row) and approve the Windows prompt. Close the normal copy first, since both want port 8765.

**No notifications.** Settings > System > Notifications: make sure notifications are on and Do not disturb is off.

## Coming from home-presence or rfmon

- **home-presence** settings, data and the scheduled task move over by themselves: `%USERPROFILE%\.home-presence` is renamed to `.homenet` the first time homenet runs, `HOME_PRESENCE_...` settings still work (a `HOMENET_...` one wins), and `autorun install` replaces the old "home-presence check" task. Commands are the same, with `homenet` instead of `home_presence`.
- **rfmon** is now the page's live tabs. Its terminal dashboard is gone: the S, L, N, P and R keys are buttons on the Tools and Survey tabs, `rfmon --once --save` is `python -m homenet snapshot`, `--capture` is **Start capture** with `web --admin`, `--sniff-ble` is **Record Bluetooth LE adverts**, `--notify` is `HOMENET_EVENT_TOASTS=true`, and `--alert-dbm` / `--ping-target` / `--no-ping` / `--no-ble` / `-i` are the settings above. Files that used to go in rfmon's `captures\` now go in the data folder's `captures\` and `surveys\`.

## Development

```
pytest
```

The tests use fake `Get-NetNeighbor`, `arp -a`, `netsh`, `route print`, `pktmon` and Bluetooth output, plus a temporary data folder. They never ping, scan, capture, download, call maclookup.app, show toasts or touch `%USERPROFILE%\.homenet`.

Code: `homenet.presence`, `poll`, `lan` and `ble` are the who's-home check; `homenet.monitor` is the live monitor (`engine.Monitor` ties together `wifi`, `channels`, `bluetooth`, `blescan`, `ping`, `alerts`, `survey`, `capture` and `records`); `homenet.web` serves `static\` and the API.

## License

MIT. See [LICENSE](LICENSE).
