"""Is anything of this project left in the account?  python scripts/leftovers.py --region eu-central-1

It asks each service directly instead of trusting the state file, because the leftovers that cost
money are the ones the state has forgotten. It only reads.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from typing import Any

Client = Callable[[str], Any]


def pages(client: Any, operation: str, key: str, **arguments: Any) -> Iterable[Any]:
    for page in client.get_paginator(operation).paginate(**arguments):
        for part in key.split("."):
            page = page.get(part) or {}  # AWS leaves out what is empty
        yield from page


def find(client: Client, project: str) -> dict[str, list[str]]:
    ours = lambda text: project in (text or "")  # noqa: E731
    tag = [{"Name": "tag:project", "Values": [project]}]
    ec2, checks = client("ec2"), {}
    checks["load balancers"] = [b["LoadBalancerArn"] for b in pages(client("elbv2"), "describe_load_balancers", "LoadBalancers") if ours(b["LoadBalancerName"])]
    checks["ECS clusters"] = [arn for arn in pages(client("ecs"), "list_clusters", "clusterArns") if ours(arn)]
    checks["CloudFront distributions"] = [d["Id"] for d in pages(client("cloudfront"), "list_distributions", "DistributionList.Items") if ours(d["Comment"])]
    checks["public addresses"] = [a.get("PublicIp", "?") for a in ec2.describe_addresses(Filters=tag)["Addresses"]]
    checks["networks"] = [v["VpcId"] for v in ec2.describe_vpcs(Filters=tag)["Vpcs"]]
    checks["network interfaces"] = [
        n["NetworkInterfaceId"] for v in checks["networks"] for n in ec2.describe_network_interfaces(Filters=[{"Name": "vpc-id", "Values": [v]}])["NetworkInterfaces"]
    ]
    checks["tables"] = [t for t in pages(client("dynamodb"), "list_tables", "TableNames") if ours(t)]
    checks["buckets"] = [b["Name"] for b in client("s3").list_buckets()["Buckets"] if ours(b["Name"])]
    checks["secrets"] = [s["Name"] for s in pages(client("secretsmanager"), "list_secrets", "SecretList") if ours(s["Name"])]
    checks["image repositories"] = [r["repositoryName"] for r in pages(client("ecr"), "describe_repositories", "repositories") if ours(r["repositoryName"])]
    checks["log groups"] = [g["logGroupName"] for g in pages(client("logs"), "describe_log_groups", "logGroups") if ours(g["logGroupName"])]
    checks["alarms"] = [a["AlarmName"] for a in pages(client("cloudwatch"), "describe_alarms", "MetricAlarms") if ours(a["AlarmName"])]
    checks["dashboards"] = [d["DashboardName"] for d in pages(client("cloudwatch"), "list_dashboards", "DashboardEntries") if ours(d["DashboardName"])]
    checks["topics"] = [t["TopicArn"] for t in pages(client("sns"), "list_topics", "Topics") if ours(t["TopicArn"])]
    checks["roles"] = [r["RoleName"] for r in pages(client("iam"), "list_roles", "Roles") if ours(r["RoleName"])]
    kms = client("kms")
    # A deleted key waits seven days before it is gone, and costs nothing while it waits.
    checks["keys"] = [
        a["AliasName"]
        for a in pages(kms, "list_aliases", "Aliases")
        if ours(a["AliasName"]) and kms.describe_key(KeyId=a["TargetKeyId"])["KeyMetadata"]["KeyState"] != "PendingDeletion"
    ]
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", default="eu-central-1")
    parser.add_argument("--project", default="cloud-deploy-kit")
    options = parser.parse_args()
    import boto3

    found = find(lambda service: boto3.client(service, region_name=options.region), options.project)
    for kind, items in found.items():
        print(f"{kind:26} {', '.join(items) if items else 'none'}")
    left = sum(len(items) for items in found.values())
    print("Nothing is left." if not left else f"{left} things are left. Remove them in the console, or they may go on costing money.")
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
