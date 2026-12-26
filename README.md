# Cloud Deploy Kit

Takes an AI application that runs on somebody's machine and turns it into a service that can be put in the cloud: hardened images, rate limits, and a hard cap on what the language model may cost.

*This is a personal demo project on synthetic data.* The application it deploys is [Ask Your Database](https://github.com/ethanzaidev-collab/ask-your-database), unchanged, at a fixed commit.

> **Status: work in progress.** Everything below runs on one machine, in a stack built like the one in the cloud. The infrastructure code, the release pipeline and the runbook are written and **statically checked, but nothing has been created in a cloud yet**. Numbers that need a real cloud say "not measured".

## What it does

- **A hard cost limit.** The gate is the only service that holds the model key. Before each call it books the most that call can cost, in one atomic step, against a daily and a monthly limit. If the amount does not fit, the call is not made.
- **The demo keeps working at the limit.** Instead of an error, the visitor gets the application's offline answers and a line at the top of the page that says why.
- **Limits per visitor.** Streamlit sends questions through a WebSocket, so a limit on HTTP requests does not see them. The edge counts the messages inside each connection and slows down the source that sends too many. It also drops the messages Streamlit means for developers. No visitor can use more than a fifth of the day's model budget.
- **One switch turns it off.** No model call is made from that moment on, and the page follows within seconds. The running services cannot turn it back on.
- **Small images.** Built from the official Python image by copying only what the program loads: no shell, no package manager. The record of each system package comes along, so that a scanner still sees it. The build fails on a serious vulnerability that nobody has judged.
- **One number per question.** It is in every log line from the application to the model provider, and opens the whole chain in Grafana. The question's text is in none of those logs.
- **An audit log that outlives the container.** It is copied out every minute. If somebody rewrites it, the stored copy stays and an alarm goes off.
- **Infrastructure as code** for AWS, with an encrypted state, a role per service, and a price list you can print before creating anything. The [same structure for Azure](infra/azure/README.md) is there to read, not to run.
- **Releases that undo themselves.** Build once, scan, wait for a person, release, check from outside. If the new version does not become healthy, both services go back. GitHub holds no cloud key.

## How it works

```
                    on AWS: CloudFront, internal load balancer
                    here:   Caddy
                      │
browser ──HTTPS──►────┴──► edge ──► app (Ask Your Database, unchanged) ──► audit log ──► archive
                            │         │
                            └──────► gate ──► model provider
                                      │
                                      └──► ledger (DynamoDB)
```

The edge, the application and the archiver are one task. The gate is a service of its own with its own role, because containers in one task share their rights: whoever broke into the application could otherwise change the ledger.

The application is pointed at the gate with `ANTHROPIC_BASE_URL`, a setting its client library already has.

## Run it

You need Docker with Compose, Python 3.11 or newer, and Make.

```bash
make up            # https://localhost:8290, offline, no key needed
make down          # stops everything and deletes its volumes
```

The certificate is made on the spot by the local proxy, so the browser will warn about it. If parts of the page are missing right after `make up`, reload: Chrome drops all its connections when Docker creates a network.

```bash
make up-fake       # a stand-in model provider, a budget of forty cents, and Grafana on http://localhost:8292
make up-full       # the same dashboards without the stand-in
```

To use a real model, copy `.env.example` to `.env` and add a key. This path has only been run against the stand-in provider so far, not against the real service.

## Tests

```bash
make setup         # once
make lint test     # unit, property and socket tests; the ledger tests run on a local DynamoDB
make mutants       # removes one protection at a time and requires the tests to fail
make up smoke      # the running stack, through a real Chrome
make tools         # scanners and OpenTofu, each checked against a digest
make scan secrets  # known vulnerabilities; and secrets in history, files, images and logs
make flood alerts  # with make up-fake: ten visitors against one flood; then the alerts it raised
make drills        # break the stack in eleven ways and time each recovery
make load          # visitors, a crowd and a flood, at the size the site has on AWS
make infra         # the infrastructure code, as far as that is possible without an account
```

## Review, drills and load

[docs/REVIEW.md](docs/REVIEW.md) lists what a review by enumeration found and how it was fixed: nine findings, among them a message with which any visitor could empty the cache of all others, and a budget that one visitor could use up alone. [docs/RELIABILITY.md](docs/RELIABILITY.md) has eleven drills with recovery times and a load test at the size the site has on AWS.

Measured on 2026-12-26 on one machine with a stand-in for the model, whose own time is not included:

| | |
|---|---|
| The application crashes | ready again after 1.0 s |
| The ledger hangs | offline answers after 4.1 s, no paid call |
| The ledger is lost | restored from an export with the same totals in 2.6 s |
| 10 people asking one question after another, half a processor | answer in 2.1 s (median), 3.5 s (95%) |
| The same with one visitor flooding the site | 2.9 s and 5.2 s; nobody else is refused |
| On AWS | not measured |

## In the cloud

`make cost` prints what the site costs per month from AWS's public price list: 63.10 USD in Frankfurt on 2026-12-26, without tax and traffic. [docs/RUNBOOK.md](docs/RUNBOOK.md) has the steps for going live, releasing, going back, a cost alarm, restoring and tearing down. [docs/PRODUCTION.md](docs/PRODUCTION.md) says what I would do differently for a client.

**Why not only the cloud's own budget alarm?** AWS updates that figure a few times a day and reports it later still. It tells you about yesterday's bill; it does not stop the next call.

**Is a cost gate new?** No. [LiteLLM](https://docs.litellm.ai/docs/proxy/budget_reservation) also books before it calls, and does far more. This one is small enough to read in one sitting, has property tests for its limit, and answers offline when the limit is reached.

## Known limits

- **Nothing has run in a cloud yet.** Start-up, release, rollback and recovery times there are not measured.
- The gate has only talked to a stand-in for the model provider, not to the real service.
- With half a processor the site is for a handful of people who ask at the same moment. More wait longer; 40 can be connected, the next ones are told that it is full.
- When the disk is full, the application withholds its answers, as it should, but leaves one line of its audit log half written.
- A conversation lives in the memory of the application. It ends when that container restarts, so also with every release.
- There is one task. When it dies, the site is gone until the next one is up.
- In the cloud the application's task can open HTTPS connections to anywhere, because it needs the registry and the log service. On the local stack it cannot.
- Between CloudFront and the load balancer the connection is plain HTTP inside AWS. TLS there needs a domain of our own.
- The limit is only as right as the price table in `services/gate/pricing.py`, which is kept by hand. Models that are not in it are refused.
- A call that ends without a usable reply stays booked at its worst case, so the limit can be reached before that much was really spent.
- One visitor with many addresses gets many allowances. The cost limit still holds for all of them together. An office behind one address shares one allowance.
- The page needs `unsafe-inline` and `unsafe-eval` for scripts, because Streamlit and its charts do.
- Five known vulnerabilities in system libraries have no fix from Debian. `security/accepted.json` says why each does not apply here, and when it has to be looked at again.
- On Azure two adapters are missing. The code there shows the structure only.

## License

MIT
