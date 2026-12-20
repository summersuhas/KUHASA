#!/usr/bin/env python3
import os
import aws_cdk as cdk
from kuhasa_stack import KuhasaStack

app = cdk.App()
gateway_frontend = str(app.node.try_get_context("gateway_frontend")).lower() in ("true", "1", "yes")
KuhasaStack(
    app,
    "KuhasaFogShieldGatewayStack" if gateway_frontend else "KuhasaFogShieldStack",
    env=cdk.Environment(
        account=os.getenv("CDK_DEFAULT_ACCOUNT"),
        region=os.getenv("CDK_DEFAULT_REGION", "us-east-1"),
    ),
)
app.synth()
