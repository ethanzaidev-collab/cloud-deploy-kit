# From this demo to production

The demo is small on purpose. For a client's application these are the differences that matter, roughly in the order in which I would make them.

| Demo | Production | Why |
|---|---|---|
| One task; a crash means a short gap | At least two, in two zones | Needs an application that keeps its sessions outside its memory. This one does not, so a visitor would lose the conversation. |
| Half a processor for the site | Measured with the client's own application, then sized, with a second task that starts under load | Here it is enough for a handful of people asking at the same moment. |
| Default CloudFront address, plain HTTP between CloudFront and the balancer inside AWS | Own domain, certificates on both hops, TLS 1.2 or newer enforced | The minimum TLS version can only be set together with an own certificate. |
| Anyone may ask | Sign-in, and limits per user | An address is a weak identity: an office shares one, an attacker has many. |
| One budget, and a share of it per address | A budget per customer under the total | An address is not a customer. |
| Tasks have public addresses for the way out | Private subnets with a NAT gateway or endpoints, and a list of allowed destinations | Today a broken-into application could send data to any HTTPS address. On the local stack it cannot. |
| No web application firewall | One, in front of ordinary HTTP interfaces | It does not see inside a WebSocket, so here it would add cost and little else. |
| Alarms by e-mail | An on-call tool, and a test alarm every month | |
| Logs for two weeks, audit log for one | What the law and the contract say | |
| One account | Separate accounts for test and production | A mistake in one cannot reach the other. |
| One region | A decision about how long an outage may last | A second region roughly doubles the bill. |
| Infrastructure applied from the owner's machine | Applied by a pipeline after a reviewed plan | With one owner the machine is simpler; with a team it is not. |
