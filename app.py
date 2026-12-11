#!/usr/bin/env python3
import os

import aws_cdk as cdk

from spawncloud.web_stack import WebStack

app = cdk.App()

WebStack(
    app,
    "SpawnCloudWeb",
    # us-east-1 es obligatorio: CloudFront solo usa certificados de esa región.
    env=cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region="us-east-1"),
)

app.synth()
