from __future__ import annotations

import boto3
from leftovers import find

REAL = {}


class Pretend:
    """Answers like an account, and uses the real client's description to refuse calls that do not exist."""

    def __init__(self, service: str, answers: dict[str, dict]) -> None:
        self._real = REAL.setdefault(service, boto3.client(service, region_name="eu-central-1", aws_access_key_id="x", aws_secret_access_key="x"))
        self._answers = answers

    def get_paginator(self, operation: str):
        assert self._real.can_paginate(operation), operation
        answer = self._answers.get(operation, {})
        return type("Pages", (), {"paginate": lambda _, **__: [answer]})()

    def __getattr__(self, operation: str):
        shape = self._real.meta.service_model.operation_model(self._real.meta.method_to_api_mapping[operation]).output_shape
        empty = {name: [] for name, member in shape.members.items() if member.type_name == "list"}
        return lambda **_: empty | self._answers.get(operation, {})


def account(**services: dict[str, dict]):
    return lambda service: Pretend(service, services.get(service, {}))


def test_an_empty_account_has_nothing_left():
    assert not any(find(account(), "cloud-deploy-kit").values())


def test_what_the_state_forgot_is_found_and_strangers_are_not():
    balancers = [{"LoadBalancerArn": "arn-1", "LoadBalancerName": "cloud-deploy-kit"}, {"LoadBalancerArn": "arn-2", "LoadBalancerName": "shop"}]
    aliases = [{"AliasName": "alias/cloud-deploy-kit-state", "TargetKeyId": "k"}]
    found = find(
        account(
            elbv2={"describe_load_balancers": {"LoadBalancers": balancers}},
            cloudfront={"list_distributions": {"DistributionList": {"Items": [{"Id": "E1", "Comment": "cloud-deploy-kit"}]}}},
            s3={"list_buckets": {"Buckets": [{"Name": "cloud-deploy-kit-state-1"}, {"Name": "photos"}]}},
            ec2={"describe_vpcs": {"Vpcs": [{"VpcId": "vpc-1"}]}, "describe_network_interfaces": {"NetworkInterfaces": [{"NetworkInterfaceId": "eni-1"}]}},
            kms={"list_aliases": {"Aliases": aliases}, "describe_key": {"KeyMetadata": {"KeyState": "PendingDeletion"}}},
        ),
        "cloud-deploy-kit",
    )
    assert {kind: items for kind, items in found.items() if items} == {
        "load balancers": ["arn-1"],
        "CloudFront distributions": ["E1"],
        "buckets": ["cloud-deploy-kit-state-1"],
        "networks": ["vpc-1"],
        "network interfaces": ["eni-1"],
    }
