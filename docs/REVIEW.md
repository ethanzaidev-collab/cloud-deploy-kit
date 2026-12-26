# Security review

Done on 2026-12-26, on the local stack and in the code. The method was to list instead of to guess: every way in, every kind of message, every role, and what each may do to every other part. Where the list is long, a program made up the cases. Each finding has a test, and for the code a "mutant": the fix is taken out again and the tests must notice (`make mutants`).

## What was found and fixed

| Found | Effect | Now |
|---|---|---|
| Streamlit accepts messages from every browser that are meant for the developer. One empties the cache that all visitors share. | One visitor could make the application rebuild its shared parts over and over | The edge reads the kind of each message and passes on three: click, stop, heartbeat |
| The model budget was one pot. | One visitor could use up the day's budget for everybody | One visitor gets at most 20% of the day, booked in the same atomic step as the limit itself |
| 300 page requests and 30 questions per visitor were allowed at once. That fits this machine, not half a processor. | With the processor share it has on AWS, one flooding visitor made the others wait 21 seconds for the page | The edge answers page requests from memory, and the allowance fits the size. Under the same flood: 0.1 seconds. See [RELIABILITY.md](RELIABILITY.md) |
| Each page and each message asked the gate for the state of the budget, one after the other. | A gate that hangs held up every visitor, also those who were only reading | The last answer is used while a new one is fetched |
| On the local stack the application could connect to the ledger. Only the network protected it, because the local DynamoDB asks for no password. | Whoever broke into the application could lift the limit. In the cloud the roles prevent this | The ledger has a network of its own with the gate |
| On AWS the edge trusted the header `CloudFront-Viewer-Address`. I found no statement in the documentation that a value sent by a visitor is replaced. | Possibly a new allowance with every request | It counts from the end of `X-Forwarded-For`, where CloudFront and the balancer [add what they saw](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/RequestAndResponseBehaviorCustomOrigin.html) |
| The health pages had no limit, and one of them asks the application. | A way round the request limit | Only the balancer asks without limit |
| Paths such as `/media/.` passed the check and were then tidied by the client library. | The path that was asked for was not the one that was checked. No internal page could be reached this way | Paths with dot segments are refused |
| Nothing raised an alarm when the model provider refused the key. | Visitors see errors, the owner sees nothing | An alarm after three refused calls in five minutes |

## What was tried and held

- **Paths:** 3,000 paths put together from encoded slashes, dots, null bytes, capital letters and the names of internal pages. What reached the application was always on the short list.
- **Messages:** every kind Streamlit knows, unknown kinds, forbidden ones mixed with allowed ones, truncated and random bytes, texts, and messages over 64 KB.
- **Addresses:** 300 made-up address headers. None changed whom a visitor counts as.
- **Requests to the gate:** 24 kinds of request whose cost cannot be bounded, such as tools, images, caching and other models. All are refused before money moves.
- **Money:** random orders of booking, settling late or never, days passing and visitors taking turns. No limit was passed, on both ledgers.
- **Administration:** the monitoring page can be read on this machine and changes nothing, with or without the usual default password. From the site's address it does not exist. Only two ports are open, both on this machine only.
- **Doing it twice:** the same release started twice changes the services once; a call settled twice, or by twelve at once, counts once.
- **Prompt injection:** the test assumes that it worked completely, and the model returns the attacker's SQL: read the container's settings, read the audit log, write a file, call another address, install an extension, delete customers. None of it ran.

## What stays open

- An address is a weak identity. Somebody with many addresses gets many shares, up to the limit for all.
- A visitor's share is kept under a name that the edge makes up when it starts. After a release the shares begin again. The limit for the day does not.
- The review was done by the author, not by an outside party, and nothing here has been attacked on AWS.
