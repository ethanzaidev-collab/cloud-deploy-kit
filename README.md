# Cloud Deploy Kit

Takes an AI application that runs on somebody's machine and turns it into a service that can be put in the cloud: hardened images, rate limits, and a hard cap on what the language model may cost.

*This is a personal demo project on synthetic data.* The application it deploys is [Ask Your Database](https://github.com/ethanzaidev-collab/ask-your-database), unchanged, at a fixed commit.

> **Status: work in progress.** What runs today is the production-like stack on one machine. Nothing has been created in a cloud yet, and there is no infrastructure code or release pipeline in this repository so far.

## What works today

- **A hard cost limit.** The gate is the only container that holds the model key. Before each call it books the most that call can cost, in one atomic step, against a daily and a monthly limit. If the amount does not fit, the call is not made.
- **The demo keeps working at the limit.** Instead of an error, the visitor gets the application's offline answers and a line at the top of the page that says why.
- **Limits per visitor.** Streamlit sends questions through a WebSocket, so a limit on HTTP requests does not see them. The edge counts the messages inside each connection and slows down the source that sends too many.
- **Closed by default.** Only the paths a browser needs are served. The application container has no route to the internet, runs without root on a read-only file system, and holds no key.

## How it works

```
browser ──HTTPS──► proxy ──► edge ──► app (Ask Your Database, unchanged)
                              │         │
                              └──────► gate ──► model provider
                                        │
                                        └──► ledger (DynamoDB)
```

The application is pointed at the gate with `ANTHROPIC_BASE_URL`, a setting its client library already has.

## Run it

You need Docker with Compose, Python 3.11 or newer, and Make.

```bash
make up            # https://localhost:8290, offline, no key needed
make down          # stops everything and deletes its volumes
```

The certificate is made on the spot by the local proxy, so the browser will warn about it.

```bash
make up-fake       # a stand-in model provider and a budget of ten cents, to watch the limit being reached
```

To use a real model, copy `.env.example` to `.env` and add a key. This path has only been run against the stand-in provider so far, not against the real service.

## Tests

```bash
make setup         # once
make lint test     # unit, property and socket tests; the ledger tests run on a local DynamoDB
make mutants       # removes one protection at a time and requires the tests to fail
make up smoke      # the running stack, through a real Chrome
```

## Known limits

- A conversation lives in the memory of the application, so it ends when that container restarts.
- The limit is only as right as the price table in `services/gate/pricing.py`, which is kept by hand. Models that are not in it are refused.
- A call that ends without a usable reply stays booked at its worst case, so the limit can be reached before that much was really spent.
- The page needs `unsafe-inline` and `unsafe-eval` for scripts, because Streamlit and its charts do.
- The base image has known vulnerabilities in system packages for which Debian offers no fix. The Python packages had none rated high or critical on 2026-12-25.
- One visitor with many addresses gets many allowances. The cost limit still holds for all of them together.

## License

MIT
