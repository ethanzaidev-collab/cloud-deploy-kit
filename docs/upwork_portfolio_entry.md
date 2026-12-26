# Upwork portfolio entry

The fields fit the limits of Upwork's portfolio form that the entry of [Ask Your Database](https://github.com/ethanzaidev-collab/ask-your-database) noted on 25 December 2026: title 70 characters, role 100, description 600, five skills. The figures are those in the README. Change both together.

## Title

AI App Deployment Kit: Docker, AWS Code, Hard LLM Cost Limit

(60 characters)

## Your role

DevOps and AI Engineer (personal demo project, built end to end)

(64 characters)

## Description

Your AI prototype works on your laptop. What stands between it and real users? This kit takes one such app, unchanged, and adds what was missing: small hardened Docker images, limits per visitor, a hard cap on LLM spending booked before each call, monitoring, alerts, backups and a release pipeline that undoes a bad version. Eleven failure drills with measured recovery times; a load test with an attacker in it. 255 automated tests plus 49 in a real browser. AWS code (OpenTofu) is checked but not yet run there; all figures are from one machine. Personal demo, synthetic data.

(579 characters, plain text)

## Skills to tag

Docker, Amazon Web Services, DevOps, Python, Terraform

Pick the closest names the form offers. The infrastructure code is written for OpenTofu, the open-source branch of Terraform.

## Content, in this order

1. Cover image: `docs/images/cover.jpg`
2. Demo video: `docs/demo.mp4` (1 min 57 s, captions on screen, no sound). If the form does not take the file, put it on YouTube and add the link.
3. `docs/images/budget-used-up.jpg`: what a visitor sees at the limit
4. `docs/images/flood.jpg`: ten visitors against one flood
5. `docs/images/one-question.jpg`: one question, followed to the model provider and back
6. Link: https://github.com/ethanzaidev-collab/cloud-deploy-kit

## Longer description

For a proposal or a cover letter.

**Problem.** An AI application that runs on a laptop is not a service. Its owner worries about five things: a model bill that runs away overnight, a leaked key, a release that breaks the site, an outage nobody can explain, and lost data.

**Solution.** I took an existing application, did not change a line of it, and built what it lacked around it. A small service between the application and the model books the most each call can cost before the call is made; at the limit it makes none, and the visitor gets offline answers and a line that says why. A proxy in front counts requests and WebSocket messages per visitor and holds back the one that floods. The images have no shell and no package manager, and a serious vulnerability stops the build. One number follows a question through every log and opens the whole chain on a dashboard. The infrastructure for AWS is code, with a price list before anything is created, and a release that does not become healthy is taken back.

**Result.** Measured on one machine: a crashed application is ready again after 1.0 second on a quiet machine, and after up to 20.7 seconds on one full of other work. A lost ledger is restored from an export in 2.6 seconds, with the same totals. While one source sent thousands of requests, ten ordinary visitors kept getting answers and none was refused. A security review by enumeration found nine weaknesses in my own work; each is fixed, with a test. 255 automated tests, 49 more in a real browser, and 35 deliberately removed protections, all noticed. Not measured yet: anything on AWS. The code there is checked, but has not been run.

**Stack.** Docker, OpenTofu (AWS: ECS Fargate, CloudFront, DynamoDB, S3; Azure to read), GitHub Actions, Python, FastAPI, Prometheus, Grafana, Tempo, k6.

This is a personal demo project on synthetic data. No client data is used.
