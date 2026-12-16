# cs-demo-ui

See whether your shots were accurate. cs-demo-ui adds a panel to CS2 demos that shows, for the player you're watching, how fast they're moving, whether they were slow enough to shoot accurately, and how well each shot was timed against their counter-strafe.

![CS2 playing a demo, with the cs-demo-ui panel at the right edge of the screen](docs/images/how-to-use/demo-with-panel.jpg)

Free and open source, for Windows. Plays CS2 demos, and old CS:GO demos too. On the web as COPE: [cope.run](https://cope.run).

**[Download the latest version](https://github.com/kauffinger/cs-demo-ui/releases/latest)** · **[Full guide with screenshots](docs/how-to-use.md)**

## What you need

- A Windows PC with CS2 installed through Steam.
- Steam running and signed in.
- A demo: a `.dem` file from your CS2 match history, FACEIT, HLTV or anywhere else. If it came packed (`.zip`, `.rar`, `.gz`…), unpack it first.

## Watch a demo

1. Download [`cs-demo-ui-windows-x64.zip`](https://github.com/kauffinger/cs-demo-ui/releases/latest/download/cs-demo-ui-windows-x64.zip), the latest release. Older ones: [releases page](https://github.com/kauffinger/cs-demo-ui/releases).
2. Right-click the zip, choose **Extract All**, and pick a folder, e.g. `C:\cs-demo-ui`. Keep the files together in that folder.
3. Start Steam.
4. Open `cs-demo-ui.exe` and drop your `.dem` file on its window, or click **Open demo…**. Dragging the demo onto `cs-demo-ui.exe` works too.

CS2 starts the demo with the panel. When CS2 closes, the window removes the panel and shows a summary. Closing the window early only minimizes it.

The first time, Windows may say it "protected your PC", because the files aren't code-signed yet. Click **More info**, then **Run anyway**. To check that your download is the real one: [checking a download](docs/code-signing.md#checking-a-download).

**VAC is off while you watch.** CS2 loads the panel only in `-insecure` mode, so that's how cs-demo-ui starts it. In that mode you can't join VAC-secured servers: to play, close CS2 and start it from Steam.

The camera starts on you if you played in the demo. Use CS2's own demo controls to pause, change speed and switch players.

## Read the panel

The large word says what the player can do right now:

- **ACCURATE** (green): slow enough that moving doesn't hurt their aim.
- **MOVING** (amber, red near full speed): too fast to shoot accurately.
- **IN AIR** (red): jumping or falling.

Below it: their speed, how far it is from the weapon's limit, and a graph of the last 2 seconds with every shot marked (a dot for an accurate shot, a cross for a moving one) and the keys they held.

Click **INFO** under the graph to see how the last shot was timed: "stopped 31 ms before" means they fired 31 ms after getting slow enough; "94 ms too early" means they fired 94 ms before.

| Mid-strafe | Shot fired too early | Clean counter-strafe |
|---|---|---|
| ![Panel showing MOVING at 196 u/s, 119 over the limit](docs/images/how-to-use/panel-moving.png) | ![Panel showing the last shot as MOVING, 94 ms too early](docs/images/how-to-use/panel-too-early.png) | ![Panel showing the last shot as ACCURATE, stopped 31 ms before](docs/images/how-to-use/panel-accurate.png) |
| Fired while still moving. | Got slow enough 94 ms after the shot. | Fired 31 ms after stopping. Moving again now; the bottom row keeps the shot's result. |

The [guide](docs/how-to-use.md#read-the-panel) explains every part.

## More you can do

Move the mouse cursor over the panel (e.g. with CS2's demo controls open) to see its buttons.

- **Replay a moment:** jump back or forward 2, 5 or 10 seconds, or step one tick at a time.
- **Step through duels:** each kill and death of the player you're watching, from 5 seconds before it. The control panel (the button left of ≡) steps through their kills, deaths and bad shots too.
- **Get a summary:** when CS2 closes, the window sums up the player's first shots and, if it sees a pattern, names one habit to practise.
- **Arrange it:** drag the panel anywhere, stretch the graph up to 10 seconds, turn off any part you don't need.

How to use each of these: [the guide](docs/how-to-use.md).

## CS:GO demos

Install **Counter-Strike: Global Offensive** (the legacy version) from your Steam library, then open the CS:GO demo in `cs-demo-ui.exe` as above. Some features are CS2 only for now: [CS:GO demos](docs/how-to-use.md#csgo-demos).

## If something goes wrong

The window says what's wrong:

| It says | What to do |
|---|---|
| Steam isn't running | Start Steam. The window carries on by itself. |
| CS2 is already open | Close CS2: cs-demo-ui has to start it. |
| FACEIT is running (or ESEA) | Close the FACEIT or ESEA client: its anti-cheat blocks the panel. |
| non-English characters | Move or rename the demo, e.g. to `C:\demos\match.dem`, and open it again. |
| don't run hud-launcher as administrator | Start it normally, and Steam too. |

- **Windows Smart App Control blocked it:** the files aren't code-signed yet ([the plan](docs/code-signing.md#code-signing-plan)). Until they are, cs-demo-ui doesn't run on a PC with Smart App Control on.
- **CS2 crashed:** nothing to do. cs-demo-ui cleans up the next time you use it.
- **No panel after a CS2 update:** the window says when CS2 is newer than this cs-demo-ui was tested on. Check the [releases page](https://github.com/kauffinger/cs-demo-ui/releases) for a newer one.

More answers: [If something goes wrong](docs/how-to-use.md#if-something-goes-wrong). Still stuck? [Open an issue](https://github.com/kauffinger/cs-demo-ui/issues).

## Is it safe?

- cs-demo-ui never asks you to turn off antivirus, add exclusions, run as administrator, open password-protected archives, or sign in to Steam. Something that does isn't this tool. Download it only from the [releases page](https://github.com/kauffinger/cs-demo-ui/releases).
- None of its files connect to the internet.
- The panel is in CS2 only while you watch: the launcher adds it when the demo starts and removes it when CS2 closes. [What it leaves on your PC](launcher/README.md#what-it-leaves).

## How accurate is it?

The panel's numbers are checked tick by tick against a separate demo parser, on demos from HLTV, matchmaking and FACEIT. What each value means: [measurement spec](docs/measurement-spec.md). How it's checked, with the results: [validation](docs/validation.md).

## For developers

Building, tools and releases: [docs/development.md](docs/development.md).

## Credits and licence

MIT ([LICENSE](LICENSE)). Built on the CS2 plugin of [CS Demo Manager](https://github.com/akiver/cs-demo-manager) by AkiVer (MIT, [plugin/LICENSE](plugin/LICENSE)). Font: Saira Semi Condensed, SIL Open Font License. Everything else inside the download: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). cs-demo-ui isn't made or endorsed by Valve.
