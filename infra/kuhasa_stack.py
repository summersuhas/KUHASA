from pathlib import Path

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigatewayv2 as apigwv2,
    aws_apigatewayv2_integrations as integrations,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cloudwatch,
    aws_dynamodb as dynamodb,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as _lambda,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_sqs as sqs,
)
from constructs import Construct


class KuhasaStack(Stack):
    """KUHASA Fog Shield: API + data + alerts + scheduled worker + web hosting.

    One CloudFront distribution serves the built frontend from S3 and proxies
    /api/* to the HTTP API, so the React app uses same-origin relative /api
    requests with no CORS or VITE_API_URL configuration in production.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        table = dynamodb.Table(
            self,
            "KuhasaTable",
            partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        topic = sns.Topic(self, "KuhasaAlertsTopic", display_name="KUHASA Fog Shield Alerts")
        alert_email = self.node.try_get_context("alert_email")
        if alert_email:
            topic.add_subscription(subs.EmailSubscription(alert_email))

        backend_dir = str(Path(__file__).resolve().parent.parent / "backend")
        frontend_dir = Path(__file__).resolve().parent.parent / "frontend"

        common_env = {
            "TABLE_NAME": table.table_name,
            "TOPIC_ARN": topic.topic_arn,
            "BEDROCK_REGION": self.region,
            "MODEL_ID": "apac.amazon.nova-lite-v1:0" if self.region == "ap-south-1" else "amazon.nova-lite-v1:0",
        }

        worker_dlq = sqs.Queue(
            self,
            "KuhasaWorkerDlq",
            retention_period=Duration.days(7),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
        )

        zip_mode = str(self.node.try_get_context("lambda_zip")).lower() in ("true", "1", "yes")
        gateway_frontend = str(self.node.try_get_context("gateway_frontend")).lower() in ("true", "1", "yes")
        if gateway_frontend:
            common_env["SERVE_FRONTEND"] = "1"
        if zip_mode:
            package_dir = Path(__file__).resolve().parent / "build" / "lambda"
            if not (package_dir / "app.py").exists():
                raise ValueError("Run python3 infra/package_lambda.py before deploying with lambda_zip=true")
            code = _lambda.Code.from_asset(str(package_dir))
            api_fn = _lambda.Function(
                self, "KuhasaApiFunction", code=code,
                runtime=_lambda.Runtime.PYTHON_3_12, handler="app.handler",
                timeout=Duration.seconds(25), memory_size=512, environment=common_env,
                log_retention=logs.RetentionDays.TWO_WEEKS,
            )
            worker_fn = _lambda.Function(
                self, "KuhasaWorkerFunction", code=code,
                runtime=_lambda.Runtime.PYTHON_3_12, handler="handler.lambda_handler",
                timeout=Duration.seconds(25), memory_size=512, environment=common_env,
                log_retention=logs.RetentionDays.TWO_WEEKS,
            )
        else:
            api_fn = _lambda.DockerImageFunction(
                self,
                "KuhasaApiFunction",
                code=_lambda.DockerImageCode.from_image_asset(backend_dir),
                timeout=Duration.seconds(25),
                memory_size=512,
                environment=common_env,
                log_retention=logs.RetentionDays.TWO_WEEKS,
            )

            worker_fn = _lambda.DockerImageFunction(
                self,
                "KuhasaWorkerFunction",
                code=_lambda.DockerImageCode.from_image_asset(
                    backend_dir, cmd=["handler.lambda_handler"]
                ),
                timeout=Duration.seconds(25),
                memory_size=512,
                environment=common_env,
                log_retention=logs.RetentionDays.TWO_WEEKS,
            )

        for fn in (api_fn, worker_fn):
            table.grant_read_write_data(fn)
            topic.grant_publish(fn)
            fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["bedrock:InvokeModel", "bedrock:Converse"],
                    resources=["*"],
                )
            )
        # Spoken verdict (/api/speak); only the API Lambda speaks.
        api_fn.add_to_role_policy(
            iam.PolicyStatement(actions=["polly:SynthesizeSpeech"], resources=["*"])
        )

        events.Rule(
            self,
            "KuhasaPeriodicEval",
            schedule=events.Schedule.rate(Duration.minutes(5)),
            targets=[
                targets.LambdaFunction(
                    worker_fn,
                    dead_letter_queue=worker_dlq,
                    retry_attempts=2,
                )
            ],
        )

        # Operational alarms: invocation failures and undelivered scheduled work.
        alarm_common = {
            "threshold": 1,
            "evaluation_periods": 1,
            "treat_missing_data": cloudwatch.TreatMissingData.NOT_BREACHING,
        }
        cloudwatch.Alarm(
            self,
            "KuhasaApiErrorsAlarm",
            metric=api_fn.metric_errors(period=Duration.minutes(5)),
            alarm_description="KUHASA API Lambda reported one or more errors in 5 minutes.",
            **alarm_common,
        )
        cloudwatch.Alarm(
            self,
            "KuhasaWorkerErrorsAlarm",
            metric=worker_fn.metric_errors(period=Duration.minutes(5)),
            alarm_description="KUHASA scheduled evaluation Lambda reported errors.",
            **alarm_common,
        )
        cloudwatch.Alarm(
            self,
            "KuhasaWorkerDlqAlarm",
            metric=worker_dlq.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(5)
            ),
            alarm_description="KUHASA scheduled evaluation failed all retries and reached its DLQ.",
            **alarm_common,
        )

        http_api = apigwv2.HttpApi(
            self,
            "KuhasaHttpApi",
            cors_preflight=apigwv2.CorsPreflightOptions(
                allow_origins=["*"],
                allow_methods=[apigwv2.CorsHttpMethod.ANY],
                allow_headers=["*"],
            ),
        )
        api_integration = integrations.HttpLambdaIntegration("ApiIntegration", api_fn)
        http_api.add_routes(
            path="/{proxy+}",
            methods=[apigwv2.HttpMethod.ANY],
            integration=api_integration,
        )
        if gateway_frontend:
            http_api.add_routes(path="/", methods=[apigwv2.HttpMethod.GET], integration=api_integration)

        api_url = http_api.url
        api_domain = api_url.replace("https://", "").replace("http://", "").rstrip("/")

        CfnOutput(self, "ApiUrl", value=api_url)
        if gateway_frontend:
            CfnOutput(self, "LiveUrl", value=api_url)
        CfnOutput(self, "TableName", value=table.table_name)
        CfnOutput(self, "TopicArn", value=topic.topic_arn)
        CfnOutput(self, "WorkerDlqArn", value=worker_dlq.queue_arn)

        host_frontend = self.node.try_get_context("host_frontend")
        if host_frontend is None:
            host_frontend = True

        if str(host_frontend).lower() not in ("false", "0", "no"):
            dist_dir = frontend_dir / "dist"
            if not dist_dir.exists():
                raise ValueError(
                    "frontend/dist not found. Run `cd frontend && npm ci && npm run build` "
                    "before `cdk deploy`, or pass `-c host_frontend=false` to deploy only the API."
                )

            site_bucket = s3.Bucket(
                self,
                "KuhasaSiteBucket",
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                removal_policy=RemovalPolicy.DESTROY,
                auto_delete_objects=True,
            )

            distribution = cloudfront.Distribution(
                self,
                "KuhasaSiteDistribution",
                comment="KUHASA Fog Shield frontend + /api proxy",
                default_root_object="index.html",
                default_behavior=cloudfront.BehaviorOptions(
                    origin=origins.S3BucketOrigin.with_origin_access_control(site_bucket),
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                    compress=True,
                ),
                additional_behaviors={
                    "/api/*": cloudfront.BehaviorOptions(
                        origin=origins.HttpOrigin(
                            api_domain,
                            protocol_policy=cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
                        ),
                        viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                        allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                        cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD_OPTIONS,
                        cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                        origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                        compress=False,
                    )
                },
                error_responses=[
                    cloudfront.ErrorResponse(
                        http_status=403,
                        response_http_status=200,
                        response_page_path="/index.html",
                        ttl=Duration.minutes(0),
                    ),
                    cloudfront.ErrorResponse(
                        http_status=404,
                        response_http_status=200,
                        response_page_path="/index.html",
                        ttl=Duration.minutes(0),
                    ),
                ],
            )

            s3deploy.BucketDeployment(
                self,
                "KuhasaSiteDeployment",
                sources=[s3deploy.Source.asset(str(dist_dir))],
                destination_bucket=site_bucket,
                distribution=distribution,
                distribution_paths=["/*"],
            )

            CfnOutput(self, "LiveUrl", value=f"https://{distribution.distribution_domain_name}")
