# Runbook

Steps for the person who owns the cloud account. Everything that creates, changes or removes something in the cloud is run by that person, not by a program on its own.

**Status: written against the documentation and tested with stand-ins. No step has been run against a real account yet.** Times marked *not measured* will be filled in after the first real run.

- [Going live](#going-live)
- [Releasing](#releasing)
- [Going back](#going-back)
- [Switching the demo off](#switching-the-demo-off)
- [A cost alarm](#a-cost-alarm)
- [The ledger does not answer](#the-ledger-does-not-answer)
- [The model does not answer](#the-model-does-not-answer)
- [The site is down](#the-site-is-down)
- [Answers are slow](#answers-are-slow)
- [Following one question](#following-one-question)
- [Changing the model key](#changing-the-model-key)
- [Restoring](#restoring)
- [Tearing down](#tearing-down)

## Going live

What it creates and what it costs, before you start: `make cost`. About 63 USD a month at the prices of 2026-12-25, plus tax, from the step `site` until you tear it down. Model calls come on top, up to the limits you set.

1. **Create the AWS account** yourself. Turn on two-factor sign-in for the root user, then make a user or an IAM Identity Center sign-in for daily work and use only that. Choose the paid plan: on the free plan AWS closes the account when the credits run out or after six months.
2. **Install the tools**: `make setup tools`, and the [AWS command line](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). Sign in with `aws configure sso` or `aws login`. Do not create access keys if you can avoid it.
3. **Fill in the settings**: copy `deploy/cloud.env.example` to `deploy/cloud.env`. The two GitHub numbers are on `https://api.github.com/repos/OWNER/NAME`, as `owner.id` and `id`.
4. **Choose a passphrase** for the first part's state, keep it in a password manager, and set it for this shell: `read -rs TF_VAR_state_passphrase && export TF_VAR_state_passphrase`.
5. Run these one at a time. Each shows a plan and waits for the word `yes`.

   | Step | Creates | Costs |
   |---|---|---|
   | `sh scripts/cloud.sh check` | nothing | nothing |
   | `sh scripts/cloud.sh bootstrap` | state bucket, KMS key, image registry, release role | about 1 USD a month |
   | `sh scripts/cloud.sh images` | the first images in the registry | cents |
   | `sh scripts/cloud.sh site` | everything else; the site is public from here on | the rest |

   The last step takes a while: AWS says that a private CloudFront origin alone can take up to 15 minutes. *Not measured.*
6. **Confirm the e-mail** that AWS sends to the alarm address. Until then no alarm arrives.
7. **In the GitHub repository**: Settings, Environments, create `production` and add yourself as required reviewer. Then Settings, Actions, Variables: set the variables that the script printed. From now on every green commit on `main` prepares a release and waits for your approval.
8. The demo now runs offline. For real answers: `sh scripts/cloud.sh key`, then `USE_MODEL=true` in `deploy/cloud.env`, then `sh scripts/cloud.sh site` again.
9. **Check** from another network: the page opens, a sample question is answered, and `sh scripts/cloud.sh status` shows two services with one running task each.

## Releasing

Push to `main`. When the tests are green the workflow *release* builds the images once, scans them and waits. Open the run and approve it. It pushes the scanned images, releases the gate, then the site, then asks the public address. The log says how long each took. *Not measured on AWS.*

Changed only settings, such as a limit? `sh scripts/cloud.sh site` applies them and restarts the tasks with the images that are running.

A visitor who is in the middle of a conversation loses it when the site is released. New visitors notice nothing.

## Going back

ECS goes back by itself when the new tasks do not become healthy or the site answers with errors, and the workflow then also takes the gate back. You get an e-mail and the workflow fails.

To go back by hand to an older commit that was released before (the registry keeps ten):

```bash
REGISTRY=... SITE_URL=https://... .venv/bin/python deploy/release.py --tag <commit>
```

## Switching the demo off

`sh scripts/cloud.sh pause "why"`. From that moment no model call is made: the switch is part of the step that books the money. Within a few seconds the page shows that the demo is switched off, and open visits are closed at their next click. `sh scripts/cloud.sh resume` switches it on again.

The services themselves cannot touch this switch. Only your credentials can.

## A cost alarm

*More than 80% used* or *used up*: no urgency. The limit is hard, and visitors get offline answers.

1. `sh scripts/cloud.sh status` shows what is booked.
2. Many questions from few sources? In the log group `/cloud-deploy-kit/web`, count `event = "question"` per `session`, and look for `visitor_slowed`. One visitor can use at most a fifth of the day (`VISITOR_PERCENT` in `deploy/cloud.env`). If it is abuse, switch the demo off or lower `EDGE_MESSAGES_PER_SECOND`.
3. Ordinary interest? Leave it, or raise `DAILY_LIMIT_USD` in `deploy/cloud.env` and run the step `site`.

*A call cost more than was reserved* (`over_reservation`): the price table is wrong. Switch the demo off, compare `services/gate/pricing.py` with the provider's price page, correct it, release, switch on.

*The AWS budget warning* is about everything else. It is hours late by design. Look at Cost Explorer, grouped by service. If in doubt, tear down.

## The ledger does not answer

The gate makes no paid call while this lasts, and visitors get offline answers. Look at the AWS Health page for DynamoDB. If only the gate has the problem, its log line says which error; `AccessDenied` means that its role was changed, and the step `site` puts it right.

## The model does not answer

The alarm *model-not-answering* means that the provider refused at least three calls in five minutes or could not be reached. The gate's log lines say which: `upstream_refused` has the status.

1. **401 or 403**: the key is wrong, expired or withdrawn. See [Changing the model key](#changing-the-model-key).
2. **429 or 529**: too many calls, or the provider is overloaded. Wait. The calls were not billed and the gate has given their money back.
3. **Unreachable, or 500 and above**: look at the provider's status page.

If it will take long, set `USE_MODEL=false` in `deploy/cloud.env` and run the step `site`: visitors then get the offline answers and a line that says so, instead of an error.

## The site is down

1. `sh scripts/cloud.sh status`. A task that died is replaced without your help. *Time not measured on AWS; on one machine a crashed application was ready again in about a second.* A task that is only slow gets two minutes before it is replaced. With one task there is a gap while that happens.
2. The task keeps dying: in the ECS console, open the service, tab *Events*, then a stopped task: it states the reason. The last lines are in `/cloud-deploy-kit/web`.
3. It began with a release: see [Going back](#going-back).
4. Out of disk: the application withholds answers when it cannot write its audit log. Restarting the task gives it an empty disk; the archive has the old log. The entry that did not fit is left behind half written, so checking that log reports a broken line at that place, and what follows it has to be read by hand.

## Answers are slow

On the dashboard, compare *Time to an answer* with the gate's log lines. If the provider is slow, wait. If not, look at the processor use of the site's task; a larger task is one number in `infra/aws/site/main.tf`.

## Following one question

Every log line about a question has the same `trace`. Copy it from an error line on the dashboard, then in CloudWatch Logs Insights, with both log groups selected:

```
fields @timestamp, service, event, ms, cost_usd, error | filter trace = "<trace>" | sort @timestamp
```

The question's line also has `session`, which is the `trace` of the visit in the edge's lines. On the local stack the same number opens the whole chain in Grafana. The question's text is in none of these. It is only in the audit log.

## Changing the model key

1. Create the new key at the provider, with a spending limit there as well.
2. `sh scripts/cloud.sh key` stores it.
3. `aws ecs update-service --cluster cloud-deploy-kit --service cloud-deploy-kit-gate --force-new-deployment` starts a gate that has read it.
4. Ask the demo a free question. Only then delete the old key at the provider.

After a leak, turn the order round: delete the old key first. The demo answers with an error until the new one is in place.

## Restoring

**The ledger.** AWS keeps every moment of the last seven days. Without the ledger today's budget could be spent a second time, so keep the demo off until it is back.

1. `sh scripts/cloud.sh pause "restoring"`.
2. `aws dynamodb restore-table-to-point-in-time --source-table-name cloud-deploy-kit-ledger --target-table-name cloud-deploy-kit-ledger-restored --use-latest-restorable-time` (or `--restore-date-time`), and wait for it.
3. Export it. The tool wants the gate's settings:
   ```bash
   export AWS_REGION=eu-central-1 GATE_DAILY_LIMIT_USD=1 GATE_MONTHLY_LIMIT_USD=10 PYTHONPATH=services
   GATE_LEDGER_TABLE=cloud-deploy-kit-ledger-restored .venv/bin/python -m gate.tool export > ledger.jsonl
   ```
4. Delete the damaged table, run the step `site` to create an empty one, then `GATE_LEDGER_TABLE=cloud-deploy-kit-ledger .venv/bin/python -m gate.tool restore < ledger.jsonl`. It refuses a table that is not empty.
5. Compare the totals with `sh scripts/cloud.sh status`, delete the table `-restored` and `ledger.jsonl`, and `resume`.

**The audit log.** Copies are in the archive bucket for seven days, one file per task. Fetch one and check that nobody changed it:

```bash
aws s3 cp s3://BUCKET/audit/2026/12/25/FILE.jsonl . && (cd .app && python -m askdb.audit ../FILE.jsonl)
```

The alarm *audit-problem* means that the file inside the container was changed after it had been stored. The stored copy is the one to trust. Treat it as a break-in: switch the demo off, keep the files, release from a clean commit.

## Tearing down

`sh scripts/cloud.sh destroy`. It asks twice, removes the site first and the registry, role and state last, and then asks each AWS service whether anything with this project's name is left. The KMS key waits seven days before it is gone, which AWS does not charge for.

Afterwards look at Cost Explorer two days later. There is no secret to remove from GitHub: the workflow never had one.
