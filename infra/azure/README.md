# The same site on Azure

**Checked statically, never created.** `make infra` checks the syntax and scans for unsafe settings. Whether Azure accepts all of it is not known.

| On AWS | Here |
|---|---|
| CloudFront, internal load balancer, network | Container Apps environment, which brings HTTPS and an address |
| Two ECS services with their own roles | Two container apps with their own identities |
| Release that goes back by itself | Single revision mode: a version that is not ready gets no visitors |
| DynamoDB table | Cosmos DB, serverless |
| S3 bucket, seven days | Blob container, seven days |
| Secrets Manager | Key Vault |
| CloudWatch alarms, AWS budget | Log query alerts, consumption budget |

## What is missing

The images are the same, but two adapters are not written, because nothing here runs yet:

- **A ledger on Cosmos DB** (`GATE_LEDGER=cosmos`). `services/gate/ledger.py` has the interface and the tests that any ledger has to pass. The gate refuses to start with a setting it does not know, so this cannot be overlooked.
- **An archive on blob storage** (`ARCHIVE_BLOB_CONTAINER`), a class with one method in `services/archive/run.py`.

Also open: which header and which proxy addresses Container Apps uses for the visitor's address. The values in `main.tf` are a guess that has to be checked on a running environment before limits per visitor can be trusted.
