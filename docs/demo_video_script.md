# Demo video

`docs/demo.mp4` is 1 min 57 s long, 1920x1080, without sound, with captions on the screen. A script drives the real stack on one machine: `tools/demo/record.py` runs the commands and operates Chrome, and `tools/demo/build.py` joins what the browser painted. The terminal in the film is a page that shows the real output of the real commands.

## What it shows

| Time | On screen | Caption |
|---|---|---|
| 0:00 | Title | An AI app that only ran on a laptop, made ready for the cloud. |
| 0:04 | `make scan` | Four small images, no shell inside. A serious known vulnerability stops the build, unless a person has judged it. |
| 0:08 | `make cost` | What AWS would cost, item by item, before anything is created. So far it all runs on one machine, not on AWS. |
| 0:16 | `make flood` starts | Now ten visitors ask questions, and one source floods the site. |
| 0:26 | The dashboard during the flood | The flood is turned away at the edge. The others keep getting their answers. |
| 0:40 | The result of `make flood` | Thousands of requests refused, and not one of the ordinary visitors. |
| 0:47 | *Show monthly revenue for 2025*, answered by the model | Most of today's dollar is spent. Before each call, the gate books the most it can cost. |
| 1:01 | *Who is our best supplier?* | The next call might go over the limit, so it is not made. The visitor gets an honest no, and when to come back. |
| 1:15 | `make alerts` | The owner has been told. |
| 1:21 | The dashboard | The booked cost comes close to the limit. It cannot cross it. |
| 1:29 | The chain of the question asked before | Any question can be followed, from the click to the model provider and back. |
| 1:35 | `scripts/drills.py` with two drills | Now break it, and time it. First the cost gate crashes. Then its ledger is lost, and comes back from an export. |
| 1:49 | End card | What it is, where the code is, how it was recorded |

## What is real, and what was arranged

- **The model.** The revenue question was answered live by GPT-6.2 Sol through a ChatGPT plan. A small bridge (`tools/demo/plan_bridge.py`) stood where the Anthropic API would. The gate counted the tokens at the API price of Claude Sonnet 5.6, so the dollars on the screen are what that model would have cost, not what was paid.
- **The stand-in.** The flood and the drills used the stand-in model provider from the tests. No plan was used for them.
- **The budget.** Nobody waited for a day's worth of visitors. Before the film a script asked ordinary questions, and between two scenes it made calls through the gate until 95 cents were booked. The one-dollar limit and every booking are the gate's own.
- **Settings for the film.** The application ran on processors 4 and 5. The gap in the cost chart is the moment when the stand-in was exchanged for the bridge.
- **Waiting.** Seven waits of 1.5 to 31.2 seconds, for the model and for long commands, are cut to 1.4 seconds at most. The times printed on the screen are the measured ones.
- **The last scene is from a second run.** In the first run it was the application that crashed, and the site was not ready for 20.7 seconds; the ledger was back after 13.0. That is far from the 1.0 second of a quiet machine, and the film has no room to explain it, so the scene was recorded again with the gate. [RELIABILITY.md](RELIABILITY.md) has the times of both runs and of four repetitions.
- **The machine was busy** with another program that used about 28 of its 32 threads. Answers and repairs were slower than in the tables of [RELIABILITY.md](RELIABILITY.md).

## How the numbers were checked

The revenue figures were compared with queries written separately against the same database: January 1,132,864.06, February 1,049,694.71 as the lowest month, December 1,920,828.25 as the highest. The recording stops with an error when a caption about the flood would not be true: if fewer than 2,000 requests were refused, if any ordinary visitor was refused or failed, or if fewer than ten questions were answered.

## If you record it again

```bash
make tools
.venv/bin/python tools/demo/record.py tools/demo/takes/new
python tools/demo/build.py tools/demo/takes/new docs/demo.mp4    # needs the package imageio-ffmpeg
```

The bridge needs the ChatGPT sign-in of Ask Your Database. A plan is for one person's own use: it may answer the question in the film, and nothing else here.
