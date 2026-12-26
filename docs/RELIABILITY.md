# What happens when something breaks, and how much it can take

Measured on 2026-12-26 on one machine (AMD Ryzen 9 7950X, 32 threads, 60 GB), with the stand-in model provider. **Nothing here was measured on AWS.** `make drills` and `make load` repeat it. The raw figures are in [measurements/](measurements/).

## Drills

`scripts/drills.py` breaks one thing at a time. A program asks for the page and for readiness ten times a second, from the place where the load balancer stands, and a real browser asks a question during and after the fault. An answer that takes longer than a second counts as none.

| What breaks | Expected | What happened | Site not ready | Repaired in |
|---|---|---|---|---|
| The application crashes | A new container within seconds; open conversations are lost | A new visitor is then answered with the model | 1.0 s | - |
| The edge crashes | The page is gone until the container is back | A new visitor is then answered with the model | 0.8 s | - |
| The gate crashes | The page stays; a question fails until the gate is back | Answered with the model; the ledger kept its total | never | 1.4 s |
| The ledger hangs | No paid call; visitors get offline answers; back to the model by itself | During: answered offline after 4.1 s, no paid call; after: answered with the model | never | 10.9 s |
| The model provider is gone | The page stays; the visitor sees an error, not a broken page; the money comes back | During: the visitor reads "The language model could not be reached. Please try again." after 1.1 s; booked nothing; after: answered with the model | never | 0.4 s |
| The model key was withdrawn | The visitor sees an error; nothing is booked; an alarm says so; a new key ends it | During: the visitor reads "The language model could not be reached. Please try again."; booked nothing; alarm 10.1 s after the first question; after: answered with the model | never | 6.8 s |
| The disk with the audit log is full | No answer without a record: the application refuses; it answers again once there is room | Before: answered with the model; at question 4: the visitor reads "This answer was withheld because it could not be written to the audit log."; after: answered with the model; the log check then reports a broken line | never | 1.7 s |
| The ledger is lost and restored from an export | The same totals as before | It was empty, then the same totals, 34 rows; answered with the model | never | 2.6 s |
| The site's containers and their disk are lost | A new, empty audit log; everything stored until then is in the archive, unbroken | 14 of 14 entries in the archive, 14 entries verified in 0.3 s; answered with the model | 2.6 s | 8.4 s |
| A release that does not start | It is reported as failed, and going back brings the page back | Reported as failed after 2.7 s; after going back: answered with the model | 3.6 s | 5.7 s |
| A cold start of the whole stack | From nothing to a page that answers, images already built | Answered with the model | - | 19.6 s |

"Site not ready" is the time in which a load balancer would have sent nobody here. The page itself stays up longer, because the edge keeps a copy for thirty seconds; it then connects by itself. "Repaired in" is the time until the broken part worked again, counted from the moment of the repair where a person has to do it.

### The same drills on a busy machine

The table is from a quiet machine, before the application was held to two processors (see below). Later the same day another program kept about 28 of the 32 threads busy, and two drills were repeated:

| Run | Application crashes: not ready | Gate crashes: not ready | Gate repaired in |
|---|---|---|---|
| Application on two processors, first | 2.5 s | never | 3.4 s |
| Application on two processors, second | 1.7 s | never | 3.1 s |
| Application on all processors, first | 19.4 s | never | 4.2 s |
| Application on all processors, second | 2.1 s | never | 5.3 s |
| While the film was recorded | 20.7 s | 16.9 s | 3.0 s |

In the film the lost ledger was back after 13.4 seconds, not 2.6. "Not ready" ends with the last late answer to the readiness check, so one answer that takes longer than a second, long after the container is back, makes the figure long. The drills stop and restart what they say they do on either machine; how long it takes depends on what else runs there.

What the drills changed:

- With a ledger that hung, a question took 18.7 seconds before the visitor got an offline answer. The gate now waits for it once and then leaves it alone for ten seconds.
- Nothing raised an alarm when the model provider refused the key. Now there is one, here and in the infrastructure code.
- The local proxy could not start a single process any more after about ten minutes, because every health check left a dead one behind. It now has an init process.
- After the full disk the application's audit log has one line that was only half written. The application says so when it checks the log, which is right, but the entry after it ends up on the same line. That is for the application to fix, and still open.

### In the cloud

| Fault | Expected | Actual |
|---|---|---|
| The task dies | ECS starts another one; the site is gone meanwhile, because there is only one | not measured |
| A bad commit | The old task keeps running until the new one is healthy; ECS goes back after three failed starts, and the workflow takes the gate back too | not measured; tested against a model of ECS |
| DynamoDB does not answer | As in the drill above | not measured |
| A cold start | Fargate has to load the images first | not measured |

## Load

`make load` gives the containers the processor share they have on AWS: half a processor for the site, a quarter for the gate. Each visitor has an address of its own, opens the page, asks one question a second later, reads for 5 to 15 seconds and starts again, for one minute. That is faster than people do it. k6 stands where the load balancer stands, so TLS and the internet are not in these times. Neither is the model: the stand-in answers at once, a real one takes seconds.

Times are median / 95th percentile.

| Visitors at once | Page | Ready | Answer | Answered | Failed | Turned away | Most memory of the application |
|---|---|---|---|---|---|---|---|
| 2 | 1 / 7 ms | 0.2 / 0.4 s | 0.8 / 1.2 s | 10 | 0 | 0 | 232 MiB |
| 5 | 1 / 1 ms | 0.2 / 0.7 s | 1.0 / 1.7 s | 25 | 0 | 0 | 240 MiB |
| 10 | 1 / 58 ms | 0.5 / 1.8 s | 2.1 / 3.5 s | 45 | 0 | 0 | 245 MiB |
| 20 | 1 / 34 ms | 3.0 / 7.6 s | 7.7 / 11.3 s | 62 | 0 | 0 | 287 MiB |
| 60 | 1 / 18 ms | 6.5 / 13.9 s | 23.7 / 34.0 s | 68 | 0 | 240 | 329 MiB |
| 10 and a flood | 63 / 219 ms | 1.6 / 3.4 s | 2.9 / 5.2 s | 38 | 0 | 0 | 278 MiB |

"Ready" is from opening the connection to the first question one can click. "Turned away" counts attempts, not people: whoever finds the demo full tries again every five seconds, and there are 40 places.

What this means:

- Up to about ten people who ask all the time are served in reasonable time: half of the answers came within 2.1 seconds, 95% within 3.5. Above that the application's processor share is used up and everybody waits longer.
- With 60, forty get in and wait 24 seconds (median). That is slow, but no question that got in failed, and the others are told that the demo is full.
- One source that sends 23,811 page requests and 47,760 messages in a minute does not get in the way. It is refused 23,217 times, and ten ordinary visitors get their answers in 2.9 seconds instead of 2.1 (median).

What the load test changed:

- **Page requests** are answered from the edge's memory. Before that, one visitor who flooded the site made the others wait 21 seconds for the page (median), and only 10 questions were answered in a minute.
- **The allowance per visitor** is 15 questions at once and then one every five seconds. It was 30, and then one every two seconds, which one visitor could use to keep the application busy.
- **The page in the edge's memory** is now renewed every five seconds, asked for or not. It used to be renewed only when somebody came, so after a quiet time the first crowd found it too old and queued for a busy application, for 20 seconds in one recording.
- **The application is held to two processors** on this machine (`APP_CPUS`). With all 32 to choose from while other programs were busy, half of the answers took 15.0 seconds or more; on two they took 2.4. Its libraries start as many threads as they see processors, and these get in each other's way.
- **Health checks on AWS** give a slow task two minutes. They had given it 30 seconds. Under load the application's answer to a health check took longer than the check allowed, so AWS could have replaced the only task, with every visit in it, exactly when most people were there.

Limits of this test: the table is from before the application was held to two processors and before the page was renewed in the background; it was not measured again, because the machine has not been quiet since. the half processor is split into 0.4 for the application and 0.1 for the edge, because Docker Compose cannot share one limit between containers. That is stricter than AWS. On the other hand a processor of this machine is probably faster than one of AWS's. Other programs run on the machine; a run is thrown away and repeated when more than eight of its 32 processors were busy.
