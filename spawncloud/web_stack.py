from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigatewayv2 as apigw,
    aws_bedrock as bedrock,
    aws_apigatewayv2_authorizers as authorizers,
    aws_apigatewayv2_integrations as integrations,
    aws_certificatemanager as acm,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cognito as cognito,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
    aws_events as events,
    aws_events_targets as events_targets,
    aws_fis as fis,
    aws_iam as iam,
    aws_lambda as _lambda,
    aws_lambda_event_sources as event_sources,
    aws_secretsmanager as secretsmanager,
    aws_pricingplanmanager as pricing,
    aws_route53 as route53,
    aws_route53_targets as targets,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_s3_notifications as s3n,
    aws_scheduler as scheduler,
    aws_scheduler_targets as scheduler_targets,
    aws_wafv2 as wafv2,
)
from constructs import Construct


class WebStack(Stack):
    """Frontend (S3 + CloudFront con dominio propio), login con Cognito y API protegida.

    IMPORTANTE: despliega este stack en us-east-1. CloudFront solo acepta
    certificados de ACM creados en esa región.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # --- Configuración (viene de cdk.json -> "context") ---------------
        domain_name = self.node.try_get_context("domain_name")          # ej. app.spawncloud.mx
        zone_name = self.node.try_get_context("hosted_zone_name")       # ej. spawncloud.mx
        zone_id = self.node.try_get_context("hosted_zone_id")           # ej. Z0123456789ABC
        cognito_prefix = self.node.try_get_context("cognito_domain_prefix")  # ej. spawncloud-login
        if not all([domain_name, zone_name, zone_id, cognito_prefix]):
            raise ValueError(
                "Faltan valores en cdk.json -> context: domain_name, hosted_zone_name, "
                "hosted_zone_id y cognito_domain_prefix"
            )

        site_url = f"https://{domain_name}"
        local_url = "http://localhost:8000"  # para probar la página en tu PC

        # ==================================================================
        # 1) Dominio: zona de Route 53 + certificado SSL (ACM)
        # ==================================================================
        zone = route53.HostedZone.from_hosted_zone_attributes(
            self, "Zone", hosted_zone_id=zone_id, zone_name=zone_name
        )

        certificate = acm.Certificate(
            self,
            "SiteCertificate",
            domain_name=domain_name,
            validation=acm.CertificateValidation.from_dns(zone),  # se valida solo
        )

        # ==================================================================
        # 2) Frontend: S3 privado + CloudFront
        # ==================================================================
        site_bucket = s3.Bucket(
            self,
            "SiteBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,  # nadie entra directo a S3
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        # --- WAF (obligatorio para el plan Free de CloudFront) ----------------
        # El plan Free permite hasta 5 reglas; aquí usamos 4.
        def managed_rule(name: str, priority: int) -> wafv2.CfnWebACL.RuleProperty:
            return wafv2.CfnWebACL.RuleProperty(
                name=f"AWS-{name}",
                priority=priority,
                statement=wafv2.CfnWebACL.StatementProperty(
                    managed_rule_group_statement=wafv2.CfnWebACL.ManagedRuleGroupStatementProperty(
                        vendor_name="AWS", name=name
                    )
                ),
                override_action=wafv2.CfnWebACL.OverrideActionProperty(none={}),
                visibility_config=wafv2.CfnWebACL.VisibilityConfigProperty(
                    sampled_requests_enabled=True,
                    cloud_watch_metrics_enabled=True,
                    metric_name=name,
                ),
            )

        web_acl = wafv2.CfnWebACL(
            self,
            "SiteWebAcl",
            name="spawncloud-web-acl",
            scope="CLOUDFRONT",  # requiere desplegar en us-east-1
            default_action=wafv2.CfnWebACL.DefaultActionProperty(allow={}),
            visibility_config=wafv2.CfnWebACL.VisibilityConfigProperty(
                sampled_requests_enabled=True,
                cloud_watch_metrics_enabled=True,
                metric_name="spawncloud-web-acl",
            ),
            rules=[
                # 1) Protección general (OWASP: XSS, inyecciones, etc.)
                managed_rule("AWSManagedRulesCommonRuleSet", 0),
                # 2) Bloquea IPs con mala reputación (bots, botnets)
                managed_rule("AWSManagedRulesAmazonIpReputationList", 1),
                # 3) Bloquea patrones de ataque conocidos (ej. Log4j)
                managed_rule("AWSManagedRulesKnownBadInputsRuleSet", 2),
                # 4) Límite por IP: más de 1000 peticiones en 5 minutos -> bloqueo
                wafv2.CfnWebACL.RuleProperty(
                    name="RateLimitPerIp",
                    priority=3,
                    statement=wafv2.CfnWebACL.StatementProperty(
                        rate_based_statement=wafv2.CfnWebACL.RateBasedStatementProperty(
                            limit=1000, aggregate_key_type="IP"
                        )
                    ),
                    action=wafv2.CfnWebACL.RuleActionProperty(block={}),
                    visibility_config=wafv2.CfnWebACL.VisibilityConfigProperty(
                        sampled_requests_enabled=True,
                        cloud_watch_metrics_enabled=True,
                        metric_name="RateLimitPerIp",
                    ),
                ),
            ],
        )

        distribution = cloudfront.Distribution(
            self,
            "SiteDistribution",
            default_root_object="index.html",
            domain_names=[domain_name],
            certificate=certificate,
            minimum_protocol_version=cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
            web_acl_id=web_acl.attr_arn,
            # Sin price_class: con el plan Free la red global completa entra en el precio ($0)
            default_behavior=cloudfront.BehaviorOptions(
                # Origin Access Control: solo CloudFront puede leer el bucket
                origin=origins.S3BucketOrigin.with_origin_access_control(site_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                compress=True,
            ),
            # Para apps de una sola página: rutas desconocidas sirven index.html
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403, response_http_status=200,
                    response_page_path="/index.html", ttl=Duration.seconds(0),
                ),
                cloudfront.ErrorResponse(
                    http_status=404, response_http_status=200,
                    response_page_path="/index.html", ttl=Duration.seconds(0),
                ),
            ],
        )

        # --- Plan de precio fijo "Free" ($0/mes) -----------------------------
        # Incluye CloudFront, el WAF de arriba y la zona de Route 53 de tu dominio,
        # sin cobros por excedente. Al hacer `cdk destroy` el plan se cancela primero.
        pricing.CfnSubscription(
            self,
            "CloudFrontFreePlan",
            plan_family="CloudFront",
            plan_tier="FREE",
            resource_arns=[
                f"arn:aws:cloudfront::{self.account}:distribution/{distribution.distribution_id}",
                web_acl.attr_arn,
                f"arn:aws:route53:::hostedzone/{zone_id}",
            ],
        )

        # Registros DNS: tu dominio apunta a CloudFront (IPv4 e IPv6)
        route53.ARecord(
            self, "SiteAliasA", zone=zone, record_name=domain_name,
            target=route53.RecordTarget.from_alias(targets.CloudFrontTarget(distribution)),
        )
        route53.AaaaRecord(
            self, "SiteAliasAAAA", zone=zone, record_name=domain_name,
            target=route53.RecordTarget.from_alias(targets.CloudFrontTarget(distribution)),
        )

        # Correo: identidad de SES ya verificada (ver README). La usan Cognito y los avisos
        ses_domain = str(self.node.try_get_context("ses_domain") or zone_name)
        ses_from = str(self.node.try_get_context("ses_from_address") or f"avisos@{ses_domain}")
        ses_identity_arn = f"arn:aws:ses:{self.region}:{self.account}:identity/{ses_domain}"

        # ==================================================================
        # 3) Cognito: User Pool sin grupos + página de login administrada
        # ==================================================================
        user_pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name="spawncloud-users",
            self_sign_up_enabled=True,
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True),
            ),
            password_policy=cognito.PasswordPolicy(
                min_length=8,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=False,
            ),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            # Los correos de cuenta salen de tu dominio con SES (no del remitente de Cognito,
            # que tiene límite de ~50 al día). El diseño lo pone el trigger custom_message
            email=cognito.UserPoolEmail.with_ses(
                from_email=ses_from,
                from_name="Spawn Cloud",
                ses_region=self.region,
                ses_verified_domain=ses_domain,
            ),
            # DESTROY para el hackatón. En producción usa RETAIN.
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Dominio de la página de login: https://<prefijo>.auth.<region>.amazoncognito.com
        user_pool_domain = user_pool.add_domain(
            "LoginDomain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=cognito_prefix),
            managed_login_version=cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
        )

        user_pool_client = user_pool.add_client(
            "WebClient",
            user_pool_client_name="spawncloud-web",
            generate_secret=False,  # una página web no puede guardar secretos
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),  # con PKCE
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
                # A dónde regresa Cognito después del login / logout
                callback_urls=[f"{site_url}/", f"{local_url}/"],
                logout_urls=[f"{site_url}/", f"{local_url}/"],
            ),
            supported_identity_providers=[
                cognito.UserPoolClientIdentityProvider.COGNITO,
            ],
            prevent_user_existence_errors=True,
            id_token_validity=Duration.hours(1),
            access_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
        )

        # Estilo de la página de login nueva. Sin esto, la página no se muestra.
        # Solo se cambia lo necesario (tema oscuro, como la página); lo demás
        # queda con los valores por defecto de Cognito.
        cognito.CfnManagedLoginBranding(
            self,
            "LoginBranding",
            user_pool_id=user_pool.user_pool_id,
            client_id=user_pool_client.user_pool_client_id,
            settings={
                "categories": {
                    "global": {
                        "colorSchemeMode": "DARK",
                        "pageHeader": {"enabled": False},
                        "pageFooter": {"enabled": False},
                        "spacingDensity": "REGULAR",
                    },
                },
            },
        )

        login_domain = f"{cognito_prefix}.auth.{self.region}.amazoncognito.com"

        # ==================================================================
        # 4) API Gateway + Lambda (Python) protegida con Cognito
        # ==================================================================
        me_fn = _lambda.Function(
            self,
            "MeFunction",
            function_name="spawncloud-me",
            runtime=_lambda.Runtime.PYTHON_3_12,
            architecture=_lambda.Architecture.ARM_64,
            handler="handler.main",
            code=_lambda.Code.from_asset("lambdas/me"),
            timeout=Duration.seconds(10),
        )

        # HTTP API: más barata y simple que REST. El authorizer JWT valida el token de
        # Cognito en API Gateway (firma, emisor, audiencia, expiración) sin Lambda extra.
        api = apigw.HttpApi(
            self,
            "Api",
            api_name="spawncloud-api",
            # Con CORS aquí, API Gateway responde los OPTIONS y pone los headers;
            # los Access-Control-* que manden las Lambdas se ignoran
            cors_preflight=apigw.CorsPreflightOptions(
                allow_origins=[site_url, local_url],
                allow_methods=[apigw.CorsHttpMethod.GET, apigw.CorsHttpMethod.POST,
                               apigw.CorsHttpMethod.PUT, apigw.CorsHttpMethod.PATCH,
                               apigw.CorsHttpMethod.DELETE, apigw.CorsHttpMethod.OPTIONS],
                allow_headers=["Content-Type", "Authorization"],
                max_age=Duration.hours(1),
            ),
            create_default_stage=False,
        )
        # Stage $default con límite de peticiones (la HTTP API no admite WAF)
        api_stage = apigw.HttpStage(
            self,
            "ApiStage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=50, burst_limit=100),
        )

        # El frontend manda el ID token: su "aud" es el client id de la página
        authorizer = authorizers.HttpUserPoolAuthorizer(
            "CognitoAuthorizer", user_pool, user_pool_clients=[user_pool_client],
        )

        def route(path: str, method: str, fn: _lambda.Function, public: bool = False) -> None:
            api.add_routes(
                path=path,
                methods=[apigw.HttpMethod[method]],
                # El id de un construct no admite "/" ni llaves
                integration=integrations.HttpLambdaIntegration(
                    f"{method}{''.join(ch for ch in path if ch.isalnum())}", fn),
                authorizer=None if public else authorizer,
            )

        route("/me", "GET", me_fn)

        # ==================================================================
        # 4b) Recargas de saldo con CoDi (pey)
        # ==================================================================
        # Tabla única: usuarios/saldo, recargas, referencias de pey y pagos
        table = dynamodb.Table(
            self,
            "MainTable",
            table_name="spawncloud",
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True  # respaldo continuo (hay dinero de por medio)
            ),
            # RETAIN: si borras el stack, la tabla con los saldos NO se borra.
            removal_policy=RemovalPolicy.RETAIN,
            # Borra solos los items con expiresAt vencido (puentes INSTANCE# de sesiones cerradas)
            time_to_live_attribute="expiresAt",
            # Stream de cambios: una recarga nueva con QR dispara el correo con el QR
            stream=dynamodb.StreamViewType.NEW_IMAGE,
        )

        # Índice DISPERSO de recargas pendientes: solo aparecen las recargas que
        # tienen el atributo "pendingShard" (se quita al pagarse o expirar).
        # La Lambda conciliadora lo consulta para no revisar toda la tabla.
        table.add_global_secondary_index(
            index_name="PendingIndex",
            partition_key=dynamodb.Attribute(name="pendingShard", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="createdAt", type=dynamodb.AttributeType.NUMBER),
            projection_type=dynamodb.ProjectionType.INCLUDE,
            non_key_attributes=["userId", "peyRef"],
        )

        # Índice DISPERSO de servidores con EC2 viva: solo aparecen los que tienen
        # "runningShard" (se pone al encender y se quita cuando la EC2 termina).
        # El taxímetro lo recorre cada minuto.
        table.add_global_secondary_index(
            index_name="RunningIndex",
            partition_key=dynamodb.Attribute(name="runningShard", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="launchedAt", type=dynamodb.AttributeType.NUMBER),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        # Índice DISPERSO de mundos con copias automáticas activas: solo aparecen los
        # que tienen "backupShard". La Lambda de copias busca los que ya tocan.
        table.add_global_secondary_index(
            index_name="BackupIndex",
            partition_key=dynamodb.Attribute(name="backupShard", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="nextBackupAt", type=dynamodb.AttributeType.NUMBER),
            projection_type=dynamodb.ProjectionType.KEYS_ONLY,
        )

        # Índice DISPERSO de usuarios con mundos (para el cobro diario de almacenamiento)
        table.add_global_secondary_index(
            index_name="StorageIndex",
            partition_key=dynamodb.Attribute(name="storageShard", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.KEYS_ONLY,
        )

        # Secreto creado a mano (ver README): {"apiKey": "...", "webhookSecret": "whsec_..."}
        pey_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "PeySecret", "spawncloud/pey"
        )

        # Montos permitidos por recarga (MXN). Se cambian en cdk.json.
        min_amount = str(self.node.try_get_context("min_recharge_mxn") or "10")
        max_amount = str(self.node.try_get_context("max_recharge_mxn") or "1000")
        recargas_env = {
            "TABLE_NAME": table.table_name,
            "PEY_SECRET_NAME": "spawncloud/pey",
            "MIN_AMOUNT_MXN": min_amount,
            "MAX_AMOUNT_MXN": max_amount,
        }

        # Código compartido (common, servers_common, worlds_common...) en una layer.
        # Lambda agrega /opt/python al sys.path, así que los imports siguen igual.
        shared_layer = _lambda.LayerVersion(
            self,
            "SharedLayer",
            layer_version_name="spawncloud-shared",
            code=_lambda.Code.from_asset("lambdas/shared"),
            compatible_runtimes=[_lambda.Runtime.PYTHON_3_12],
            compatible_architectures=[_lambda.Architecture.ARM_64],
        )

        # Correos de Cognito (código de registro, recuperar contraseña...) con la plantilla propia
        custom_message_fn = _lambda.Function(
            self,
            "CognitoMessagesFunction",
            function_name="spawncloud-cognito-messages",
            runtime=_lambda.Runtime.PYTHON_3_12,
            architecture=_lambda.Architecture.ARM_64,
            handler="custom_message.main",
            code=_lambda.Code.from_asset("lambdas/cognito"),
            layers=[shared_layer],
            timeout=Duration.seconds(5),
            environment={"SITE_URL": site_url},
        )
        user_pool.add_trigger(cognito.UserPoolOperation.CUSTOM_MESSAGE, custom_message_fn)

        def recharge_lambda(name: str, handler: str, timeout: Duration = Duration.seconds(15)) -> _lambda.Function:
            fn = _lambda.Function(
                self,
                f"{name}Function",
                function_name=f"spawncloud-{name}",
                runtime=_lambda.Runtime.PYTHON_3_12,
                architecture=_lambda.Architecture.ARM_64,
                handler=handler,
                code=_lambda.Code.from_asset("lambdas/recharges"),
                layers=[shared_layer],
                timeout=timeout,
                memory_size=256,
                environment=recargas_env,
            )
            table.grant_read_write_data(fn)
            pey_secret.grant_read(fn)
            return fn

        recharge_create_fn = recharge_lambda("recharge-create", "recharge_create.main")
        recharge_status_fn = recharge_lambda("recharge-status", "recharge_status.main")
        balance_get_fn = recharge_lambda("balance-get", "balance_get.main")
        recharge_history_fn = recharge_lambda("recharge-history", "recharge_history.main")
        pey_webhook_fn = recharge_lambda("pey-webhook", "pey_webhook.main")
        # Puede revisar hasta 50 recargas (una llamada a pey cada una)
        recharge_reconcile_fn = recharge_lambda("recharge-reconcile", "recharge_reconcile.main", timeout=Duration.minutes(5))

        # Correo con el QR de cada cobro nuevo (DynamoDB Streams). El filtro deja pasar solo
        # INSERT de recargas por QR: el resto de la tabla no invoca la Lambda (ni cuesta).
        recharge_qr_email_fn = recharge_lambda("recharge-qr-email", "recharge_qr_email.main")
        recharge_qr_email_fn.add_environment("SES_FROM_ADDRESS", ses_from)
        recharge_qr_email_fn.add_environment("SITE_URL", site_url)
        recharge_qr_email_fn.add_to_role_policy(iam.PolicyStatement(
            # SESv2 SendEmail con contenido Raw (imagen incrustada) se autoriza como SendRawEmail
            actions=["ses:SendEmail", "ses:SendRawEmail"], resources=[ses_identity_arn]))
        recharge_qr_email_fn.add_event_source(event_sources.DynamoEventSource(
            table,
            starting_position=_lambda.StartingPosition.LATEST,
            batch_size=10,
            retry_attempts=2,           # SES con un error pasajero; luego se descarta (el QR vence en 10 min)
            bisect_batch_on_error=True,
            filters=[_lambda.FilterCriteria.filter({
                "eventName": _lambda.FilterRule.is_equal("INSERT"),
                "dynamodb": {"NewImage": {
                    "sk": {"S": _lambda.FilterRule.begins_with("RECHARGE#")},
                    "method": {"S": _lambda.FilterRule.is_equal("qr")},
                }},
            })],
        ))

        # --- Red de seguridad: ejecutar la conciliadora cada N minutos -------
        reconcile_minutes = int(self.node.try_get_context("reconcile_every_minutes") or 10)
        scheduler.Schedule(
            self,
            "RechargeReconcileSchedule",
            schedule_name="spawncloud-recharge-reconcile",
            description="Concilia recargas pendientes de pagar contra pey",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(reconcile_minutes)),
            target=scheduler_targets.LambdaInvoke(recharge_reconcile_fn, retry_attempts=0),
        )

        route("/recargas", "POST", recharge_create_fn)
        route("/recargas", "GET", recharge_history_fn)
        route("/recargas/{id}", "GET", recharge_status_fn)
        route("/saldo", "GET", balance_get_fn)
        # Público: la seguridad es la firma HMAC de pey
        route("/webhooks/pey", "POST", pey_webhook_fn, public=True)

        # ==================================================================
        # 4c) Servidores de Minecraft
        # ==================================================================
        # --- Red: VPC con subredes públicas y SIN NAT (el NAT cuesta ~$32/mes)
        vpc = ec2.Vpc(
            self,
            "GameVpc",
            max_azs=3,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24)
            ],
        )
        # Tráfico EC2 <-> S3 por la red de AWS, gratis
        vpc.add_gateway_endpoint("S3Endpoint", service=ec2.GatewayVpcEndpointAwsService.S3)

        # --- Firewall: solo el puerto de Minecraft. Sin SSH: se administra con SSM.
        game_sg = ec2.SecurityGroup(
            self, "GameSecurityGroup", vpc=vpc,
            description="Spawn Cloud: Minecraft Java 25565", allow_all_outbound=True,
        )
        game_sg.add_ingress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(25565), "Minecraft Java")

        # --- Bucket de mundos: worlds/<userId>/<worldId>/world.tar.zst
        worlds_bucket = s3.Bucket(
            self,
            "WorldsBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            # RETAIN: los mundos de los usuarios NO se borran con cdk destroy
            removal_policy=RemovalPolicy.RETAIN,
            lifecycle_rules=[
                s3.LifecycleRule(abort_incomplete_multipart_upload_after=Duration.days(1)),
                # world_saved borra lo que procesa; esto limpia lo que se quede por un error
                s3.LifecycleRule(prefix="sessions/", expiration=Duration.days(1)),
            ],
        )

        # --- Permisos de la instancia (lo mínimo: es una máquina NO confiable)
        instance_role = iam.Role(
            self,
            "GameInstanceRole",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")
            ],
        )
        # Con mods, la instancia corre código de terceros: solo puede subir a SU carpeta.
        # En el rol de una EC2 el nombre de sesión es el instanceId, así que
        # ${aws:userid} = "<id del rol>:<instanceId>" y cada instancia tiene su prefijo.
        # El mundo y los mods los descarga con URLs prefirmadas: no puede leer S3.
        instance_role.add_to_policy(iam.PolicyStatement(
            actions=["s3:PutObject", "s3:AbortMultipartUpload"],
            resources=[worlds_bucket.arn_for_objects("sessions/${aws:userid}/*")],
        ))
        instance_role.add_to_policy(iam.PolicyStatement(
            actions=["cloudwatch:PutMetricData"],
            resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": "SpawnCloud"}},
        ))

        # --- Plantilla de lanzamiento: Amazon Linux 2023 ARM (Graviton)
        launch_template = ec2.LaunchTemplate(
            self,
            "GameLaunchTemplate",
            launch_template_name="spawncloud-minecraft",
            machine_image=ec2.MachineImage.latest_amazon_linux2023(
                cpu_type=ec2.AmazonLinuxCpuType.ARM_64
            ),
            security_group=game_sg,
            role=instance_role,
            require_imdsv2=True,
            # Al hacer "shutdown" desde la instancia, se TERMINA (no queda detenida cobrando disco)
            instance_initiated_shutdown_behavior=ec2.InstanceInitiatedShutdownBehavior.TERMINATE,
            block_devices=[ec2.BlockDevice(
                device_name="/dev/xvda",
                volume=ec2.BlockDeviceVolume.ebs(
                    20, volume_type=ec2.EbsDeviceVolumeType.GP3,
                    encrypted=True, delete_on_termination=True,
                ),
            )],
        )
        # Protección contra "detener" (stop): nadie puede DETENER estas instancias
        # desde la consola o la API. Solo se pueden TERMINAR. Una EC2 detenida no
        # cobra cómputo pero sí su disco, y quedaría olvidada. El "shutdown" desde
        # dentro de la instancia no cuenta como stop: la TERMINA (regla de arriba).
        launch_template.node.default_child.add_property_override(
            "LaunchTemplateData.DisableApiStop", True
        )

        # --- Correo de avisos (SES): dominio ya verificado en us-east-1

        # --- Lambdas de servidores
        servers_env = {
            **recargas_env,
            "LAUNCH_TEMPLATE_ID": launch_template.launch_template_id,
            # Versión fija: el modo económico crea versiones temporales y "$Latest" no es seguro
            "LAUNCH_TEMPLATE_VERSION": launch_template.latest_version_number,
            "SUBNET_IDS": ",".join(sn.subnet_id for sn in vpc.public_subnets),
            "WORLDS_BUCKET": worlds_bucket.bucket_name,
            "SES_FROM_ADDRESS": ses_from,
            "SITE_URL": site_url,
            "GAME_ROLE_ID": instance_role.role_id,
        }

        def server_lambda(name: str, handler: str, timeout: Duration = Duration.seconds(20),
                          folder: str = "server") -> _lambda.Function:
            fn = _lambda.Function(
                self,
                f"{name}Function",
                function_name=f"spawncloud-{name}",
                runtime=_lambda.Runtime.PYTHON_3_12,
                architecture=_lambda.Architecture.ARM_64,
                handler=handler,
                code=_lambda.Code.from_asset(f"lambdas/{folder}"),
                layers=[shared_layer],
                timeout=timeout,
                memory_size=256,
                environment=servers_env,
            )
            table.grant_read_write_data(fn)
            return fn

        server_start_fn = server_lambda("server-start", "server_start.main", Duration.seconds(30))
        server_stop_fn = server_lambda("server-stop", "server_stop.main")
        server_status_fn = server_lambda("server-status", "server_status.main")
        server_ec2_events_fn = server_lambda("server-ec2-events", "server_ec2_events.main")
        server_meter_fn = server_lambda("server-meter", "server_meter.main", Duration.seconds(55))
        # Taxímetro y estado leen ServerAlive/BootFailed: si Minecraft ya arrancó, si falló
        # o si se colgó (GetMetricData no admite restringir por recurso)
        # El apagado también: si Minecraft acaba de quedar listo, guarda en vez de cancelar
        for fn in (server_meter_fn, server_status_fn, server_stop_fn):
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["cloudwatch:GetMetricData"], resources=["*"],
            ))

        managed_tag = {"StringEquals": {"aws:ResourceTag/spawncloud:managed": "true"}}
        document_arn = f"arn:aws:ssm:{self.region}::document/AWS-RunShellScript"
        instances_arn = f"arn:aws:ec2:{self.region}:{self.account}:instance/*"

        # Encender: lanzar instancias desde la plantilla y crear la alarma
        server_start_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ec2:RunInstances", "ec2:CreateTags"], resources=["*"],
        ))
        server_start_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["iam:PassRole"], resources=[instance_role.role_arn],
        ))
        # Modo económico: EC2 Fleet (instant, solo Spot) con una versión temporal de la
        # plantilla que lleva el user data de esa sesión y se borra al lanzar
        server_start_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ec2:CreateFleet"], resources=["*"],
        ))
        server_start_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ec2:CreateLaunchTemplateVersion", "ec2:DeleteLaunchTemplateVersions"],
            resources=[f"arn:aws:ec2:{self.region}:{self.account}:launch-template/"
                       f"{launch_template.launch_template_id}"],
        ))
        # La primera vez AWS crea los roles de servicio de Spot y Fleet
        server_start_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["iam:CreateServiceLinkedRole"], resources=["*"],
            conditions={"StringEquals": {"iam:AWSServiceName": ["spot.amazonaws.com", "ec2fleet.amazonaws.com"]}},
        ))
        # Apagar (lo usan varias): SSM save-and-terminate y terminar a la fuerza,
        # SOLO sobre instancias con la etiqueta spawncloud:managed=true
        for fn in (server_start_fn, server_stop_fn, server_meter_fn):
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ssm:SendCommand"], resources=[instances_arn],
                conditions={"StringEquals": {"ssm:resourceTag/spawncloud:managed": "true"}},
            ))
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ssm:SendCommand"], resources=[document_arn],
            ))
            # ModifyInstanceAttribute: quitar DisableApiStop, que también bloquea terminar
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ec2:TerminateInstances", "ec2:ModifyInstanceAttribute"],
                resources=[instances_arn], conditions=managed_tag,
            ))
        for fn in (server_ec2_events_fn, server_meter_fn):
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ec2:DescribeInstances"], resources=["*"],
            ))
        # Si alguna instancia llega a "detenida" (p. ej. mantenimiento de AWS),
        # los eventos de EC2 la terminan
        server_ec2_events_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ec2:TerminateInstances", "ec2:ModifyInstanceAttribute"],
            resources=[instances_arn], conditions=managed_tag,
        ))
        # Limpia alarmas de inactividad de versiones anteriores (ahora la vigila el taxímetro)
        server_ec2_events_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:DeleteAlarms"],
            resources=[f"arn:aws:cloudwatch:{self.region}:{self.account}:alarm:spawncloud-idle-*"],
        ))

        # ==================================================================
        # 4d) Mundos, copias de seguridad y almacenamiento
        # ==================================================================
        worlds_api_fn = server_lambda("worlds-api", "worlds_api.main", Duration.seconds(30), "worlds")
        # Copia el guardado aceptado dentro de S3; con mundos grandes tarda
        world_saved_fn = server_lambda("world-saved", "world_saved.main", Duration.minutes(5), "worlds")
        world_backups_fn = server_lambda("world-scheduled-backups", "world_scheduled_backups.main", Duration.minutes(5), "worlds")
        storage_renewal_fn = server_lambda("storage-renewal", "storage_renewal.main", Duration.minutes(5), "worlds")

        for fn in (worlds_api_fn, world_backups_fn, storage_renewal_fn, world_saved_fn):
            worlds_bucket.grant_read_write(fn, "worlds/*")
            worlds_bucket.grant_delete(fn, "worlds/*")
        worlds_bucket.grant_read(world_saved_fn, "sessions/*")
        worlds_bucket.grant_delete(world_saved_fn, "sessions/*")
        # Firma las URLs del mundo y escribe la lista de mods que descarga la instancia
        worlds_bucket.grant_read(server_start_fn, "worlds/*")
        worlds_bucket.grant_put(server_start_fn, "worlds/*/mods.json")
        for fn in (worlds_api_fn, world_backups_fn, storage_renewal_fn, world_saved_fn):
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ses:SendEmail"], resources=[ses_identity_arn],
            ))

        # Guardados que sube la instancia (se validan contra el tope) y cambios del
        # mundo vigente (se anota su tamaño)
        worlds_bucket.add_event_notification(
            s3.EventType.OBJECT_CREATED,
            s3n.LambdaDestination(world_saved_fn),
            s3.NotificationKeyFilter(prefix="sessions/", suffix=".tar.zst"),
        )
        worlds_bucket.add_event_notification(
            s3.EventType.OBJECT_CREATED,
            s3n.LambdaDestination(world_saved_fn),
            s3.NotificationKeyFilter(prefix="worlds/", suffix="world.tar.zst"),
        )

        for path, method in (("/mundos", "GET"), ("/mundos", "POST"),
                             ("/mundos/{worldId}", "PATCH"), ("/mundos/{worldId}", "DELETE"),
                             ("/mundos/{worldId}/copias", "POST"),
                             ("/mundos/{worldId}/copias/{backupId}", "DELETE"),
                             ("/mundos/{worldId}/copias/{backupId}/restaurar", "POST"),
                             ("/mundos/{worldId}/recuperar", "POST"), ("/mundos/{worldId}/recuperar", "DELETE"),
                             ("/mundos/{worldId}/mods", "POST"), ("/mundos/{worldId}/mods/{projectId}", "DELETE"),
                             ("/mods/versiones", "GET"), ("/mods/buscar", "GET"),
                             ("/mundos/{worldId}/modpack", "GET"),
                             ("/almacenamiento/reservar", "POST"),
                             ("/almacenamiento/renovacion", "PUT")):
            route(path, method, worlds_api_fn)

        # Modpacks: listas de mods de Forge para crear mundos (el mundo recibe una copia)
        modpacks_api_fn = server_lambda("modpacks-api", "modpacks_api.main", Duration.seconds(30), "modpacks")
        for path, method in (("/modpacks", "GET"), ("/modpacks", "POST"),
                             ("/modpacks/{modpackId}", "PATCH"), ("/modpacks/{modpackId}", "DELETE"),
                             ("/modpacks/{modpackId}/mods", "POST"),
                             ("/modpacks/{modpackId}/mods/{projectId}", "DELETE"),
                             ("/modpacks/{modpackId}/descargar", "GET")):
            route(path, method, modpacks_api_fn)

        # Modpacks con IA: la API valida y aparta el lugar; el agente (Claude Haiku 5.5
        # en Bedrock) arma la lista en segundo plano y cobra solo si sale bien
        ai_model_id = self.node.try_get_context("ai_model_id") or "us.anthropic.claude-haiku-5-5"
        ai_agent_fn = server_lambda("ai-modpack-agent", "modpack_agent.main", Duration.minutes(10), "ai")
        ai_agent_fn.add_environment("AI_MODEL_ID", ai_model_id)
        # Sin reintentos automáticos: un trabajo que falla se marca FAILED y no se cobra
        ai_agent_fn.configure_async_invoke(retry_attempts=0)
        ai_agent_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=["arn:aws:bedrock:*::foundation-model/anthropic.*",
                       f"arn:aws:bedrock:*:{self.account}:inference-profile/*"],
        ))
        # Los modelos de terceros en Bedrock se activan con la primera llamada vía Marketplace
        ai_agent_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["aws-marketplace:ViewSubscriptions", "aws-marketplace:Subscribe"],
            resources=["*"],
        ))
        ai_api_fn = server_lambda("ai-modpacks-api", "ai_modpacks_api.main", Duration.seconds(15), "ai")
        ai_api_fn.add_environment("AI_AGENT_FUNCTION", ai_agent_fn.function_name)

        # Bedrock Guardrails: revisa el pedido (inyección de instrucciones, insultos, odio,
        # contenido sexual y groserías) antes de lanzar el agente, y el nombre que inventa
        # el modelo antes de guardarlo. Va después del filtro local de ai_safety.py.
        # Sin el filtro de violencia: "armas", "matar zombies" o "jefes" son temas normales
        # de Minecraft. Nivel STANDARD = entiende español (necesita perfil entre regiones).
        guardrail_tier = str(self.node.try_get_context("guardrail_tier") or "STANDARD").upper()
        blocked = "Tu pedido no se puede procesar. Describe solo el tema del modpack."
        filters = [bedrock.CfnGuardrail.ContentFilterConfigProperty(
            type=t, input_strength="HIGH", output_strength="HIGH")
            for t in ("SEXUAL", "HATE", "INSULTS")]
        filters.append(bedrock.CfnGuardrail.ContentFilterConfigProperty(
            type="PROMPT_ATTACK", input_strength="HIGH", output_strength="NONE"))
        guardrail = bedrock.CfnGuardrail(
            self,
            "AiGuardrail",
            name="spawncloud-modpacks-ia",
            description="Pedidos de modpacks con IA: sin inyeccion de instrucciones, groserias ni contenido sexual",
            blocked_input_messaging=blocked,
            blocked_outputs_messaging=blocked,
            content_policy_config=bedrock.CfnGuardrail.ContentPolicyConfigProperty(
                filters_config=filters,
                content_filters_tier_config=bedrock.CfnGuardrail.ContentFiltersTierConfigProperty(
                    tier_name=guardrail_tier),
            ),
            word_policy_config=bedrock.CfnGuardrail.WordPolicyConfigProperty(
                managed_word_lists_config=[bedrock.CfnGuardrail.ManagedWordsConfigProperty(type="PROFANITY")],
                # Groserías en español (la lista administrada de AWS es en inglés)
                words_config=[bedrock.CfnGuardrail.WordConfigProperty(text=w) for w in (
                    "pendejo", "pendeja", "puto", "puta", "verga", "chingada", "chingar", "culero",
                    "cabrón", "mamada", "pinche", "joto", "maricón", "mierda", "hijo de puta", "porno",
                )],
            ),
            cross_region_config=bedrock.CfnGuardrail.GuardrailCrossRegionConfigProperty(
                guardrail_profile_arn=f"arn:aws:bedrock:{self.region}:{self.account}:guardrail-profile/us.guardrail.v1:0",
            ) if guardrail_tier == "STANDARD" else None,
        )
        guardrail_version = bedrock.CfnGuardrailVersion(
            self, "AiGuardrailVersion", guardrail_identifier=guardrail.attr_guardrail_id,
            description="Version usada por las Lambdas")
        for fn in (ai_api_fn, ai_agent_fn):
            fn.add_environment("GUARDRAIL_ID", guardrail.attr_guardrail_id)
            fn.add_environment("GUARDRAIL_VERSION", guardrail_version.attr_version)
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["bedrock:ApplyGuardrail"],
                resources=[guardrail.attr_guardrail_arn,
                           f"arn:aws:bedrock:*:{self.account}:guardrail-profile/*"],
            ))
        ai_agent_fn.grant_invoke(ai_api_fn)
        for path, method in (("/modpacks/ia", "GET"), ("/modpacks/ia", "POST"),
                             ("/modpacks/ia/{jobId}", "GET")):
            route(path, method, ai_api_fn)

        # Plantillas de configuración de Minecraft (se elige una al encender)
        templates_api_fn = server_lambda("templates-api", "templates_api.main", folder="templates")
        for path, method in (("/plantillas", "GET"), ("/plantillas", "POST"),
                             ("/plantillas/{templateId}", "PUT"),
                             ("/plantillas/{templateId}", "DELETE")):
            route(path, method, templates_api_fn)

        # Copias automáticas: revisar cada 5 minutos cuáles ya tocan
        scheduler.Schedule(
            self,
            "WorldBackupsSchedule",
            schedule_name="spawncloud-world-backups",
            description="Copias de seguridad automáticas de los mundos",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(5)),
            target=scheduler_targets.LambdaInvoke(world_backups_fn, retry_attempts=0),
        )
        # Renovación del almacenamiento reservado (y limpieza si venció sin saldo)
        scheduler.Schedule(
            self,
            "StorageRenewalSchedule",
            schedule_name="spawncloud-storage-renewal",
            description="Renueva o vence el almacenamiento reservado",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(15)),
            target=scheduler_targets.LambdaInvoke(storage_renewal_fn, retry_attempts=0),
        )

        # Rutas: GET /servidor, POST /servidor/encender, POST /servidor/apagar
        route("/servidor", "GET", server_status_fn)
        route("/servidor/encender", "POST", server_start_fn)
        route("/servidor/apagar", "POST", server_stop_fn)

        # ==================================================================
        # 4c-bis) Bot de Discord: los mismos endpoints, desde slash commands
        # ==================================================================
        # discord_application_id y discord_public_key vienen del Developer Portal de
        # Discord (no son secretos). Sin ellos el endpoint rechaza todo.
        discord_app_id = str(self.node.try_get_context("discord_application_id") or "")
        discord_public_key = str(self.node.try_get_context("discord_public_key") or "")

        # Vincular desde la página: código de un solo uso
        discord_link_fn = server_lambda("discord-link-api", "discord_link_api.main", folder="discord")
        route("/discord", "GET", discord_link_fn)
        route("/discord", "DELETE", discord_link_fn)
        route("/discord/codigo", "POST", discord_link_fn)

        # Ejecuta los comandos llamando a las Lambdas de la API con el usuario vinculado
        discord_worker_fn = server_lambda("discord-worker", "discord_worker.main", Duration.seconds(60), "discord")
        discord_worker_fn.add_environment("SERVER_STATUS_FN", server_status_fn.function_name)
        discord_worker_fn.add_environment("SERVER_START_FN", server_start_fn.function_name)
        discord_worker_fn.add_environment("SERVER_STOP_FN", server_stop_fn.function_name)
        discord_worker_fn.add_environment("RECHARGE_CREATE_FN", recharge_create_fn.function_name)
        for fn in (server_status_fn, server_start_fn, server_stop_fn, recharge_create_fn):
            fn.grant_invoke(discord_worker_fn)
        # Sin reintentos automáticos: repetir /recargar generaría otro cobro CoDi
        discord_worker_fn.configure_async_invoke(retry_attempts=0)

        # Endpoint público que llama Discord: verifica la firma y responde en < 3 s
        discord_fn = server_lambda("discord-interactions", "discord_interactions.main",
                                   Duration.seconds(10), "discord")
        discord_fn.add_environment("DISCORD_PUBLIC_KEY", discord_public_key)
        discord_fn.add_environment("DISCORD_WORKER_FN", discord_worker_fn.function_name)
        discord_worker_fn.grant_invoke(discord_fn)
        route("/discord/interacciones", "POST", discord_fn, public=True)
        CfnOutput(self, "DiscordInteractionsUrl", value=f"{api_stage.url}discord/interacciones")

        # EventBridge: cambios de estado de EC2 -> registrar inicio y fin exactos
        events.Rule(
            self,
            "Ec2StateRule",
            description="Spawn Cloud: inicio y fin de servidores (para cobrar exacto)",
            event_pattern=events.EventPattern(
                source=["aws.ec2"],
                detail_type=["EC2 Instance State-change Notification"],
                detail={"state": ["running", "shutting-down", "stopping", "stopped", "terminated"]},
            ),
            targets=[events_targets.LambdaFunction(server_ec2_events_fn, retry_attempts=4)],
        )

        # EventBridge: aviso de 2 minutos antes de que AWS reclame una Spot (modo económico)
        events.Rule(
            self,
            "SpotInterruptionRule",
            description="Spawn Cloud: AWS reclama una instancia del modo economico",
            event_pattern=events.EventPattern(
                source=["aws.ec2"],
                detail_type=["EC2 Spot Instance Interruption Warning"],
            ),
            targets=[events_targets.LambdaFunction(server_ec2_events_fn, retry_attempts=4)],
        )

        # FIS: simulacro de interrupción Spot para probar el guardado de emergencia.
        # AWS manda el aviso real de 2 minutos (metadata + EventBridge) y luego termina la
        # instancia. Solo apunta a instancias Spot con la etiqueta spawncloud:fisTarget=true,
        # que se pone a mano en la instancia de prueba: nunca toca el servidor de otro usuario.
        fis_role = iam.Role(self, "SpotDrillRole", assumed_by=iam.ServicePrincipal("fis.amazonaws.com"))
        fis_role.add_to_policy(iam.PolicyStatement(
            actions=["ec2:SendSpotInstanceInterruptions"],
            resources=[f"arn:aws:ec2:{self.region}:{self.account}:instance/*"],
        ))
        fis_role.add_to_policy(iam.PolicyStatement(actions=["ec2:DescribeInstances"], resources=["*"]))
        spot_drill = fis.CfnExperimentTemplate(
            self,
            "SpotInterruptionDrill",
            description="Spawn Cloud: simula que AWS reclama una instancia Spot (prueba del guardado)",
            role_arn=fis_role.role_arn,
            stop_conditions=[fis.CfnExperimentTemplate.ExperimentTemplateStopConditionProperty(source="none")],
            targets={"SpotDePrueba": fis.CfnExperimentTemplate.ExperimentTemplateTargetProperty(
                resource_type="aws:ec2:spot-instance",
                selection_mode="ALL",
                resource_tags={"spawncloud:fisTarget": "true"},
                filters=[fis.CfnExperimentTemplate.ExperimentTemplateTargetFilterProperty(
                    path="State.Name", values=["running"])],
            )},
            actions={"interrumpir": fis.CfnExperimentTemplate.ExperimentTemplateActionProperty(
                action_id="aws:ec2:send-spot-instance-interruptions",
                parameters={"durationBeforeInterruption": "PT2M"},
                targets={"SpotInstances": "SpotDePrueba"},
            )},
            tags={"Name": "spawncloud-spot-drill"},
        )
        CfnOutput(self, "SpotDrillTemplateId", value=spot_drill.attr_id)

        # Scheduler: el taxímetro cobra cada minuto
        scheduler.Schedule(
            self,
            "ServerMeterSchedule",
            schedule_name="spawncloud-server-meter",
            description="Cobra el tiempo de los servidores encendidos",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(1)),
            target=scheduler_targets.LambdaInvoke(server_meter_fn, retry_attempts=0),
        )

        # ==================================================================
        # 5) Subir el frontend a S3 + config.json con los valores del deploy
        # ==================================================================
        # Los íconos (~60 por página) van aparte con caché de un día: si el navegador los
        # volviera a pedir en cada visita, unas cuantas recargas bastaban para llegar al
        # límite por IP del WAF, y CloudFront respondía index.html (HTML) en lugar de
        # config.json: de ahí el error "Unexpected token '<'" de la página
        s3deploy.BucketDeployment(
            self,
            "DeployIcons",
            destination_bucket=site_bucket,
            destination_key_prefix="img/",
            sources=[s3deploy.Source.asset("frontend/img")],
            cache_control=[s3deploy.CacheControl.max_age(Duration.days(1))],
        )
        s3deploy.BucketDeployment(
            self,
            "DeploySite",
            destination_bucket=site_bucket,
            # exclude también protege img/ del borrado (prune) de este despliegue
            exclude=["img/*"],
            # HTML, JS, CSS y config.json se revalidan siempre: un deploy se ve de inmediato
            cache_control=[s3deploy.CacheControl.no_cache()],
            sources=[
                s3deploy.Source.asset("frontend", exclude=["img/*"]),
                s3deploy.Source.json_data(
                    "config.json",
                    {
                        "region": self.region,
                        "userPoolId": user_pool.user_pool_id,
                        "clientId": user_pool_client.user_pool_client_id,
                        "loginDomain": login_domain,
                        "apiUrl": api_stage.url,
                        "minRechargeMxn": float(min_amount),
                        "maxRechargeMxn": float(max_amount),
                        # Instalar el bot en la cuenta del usuario (comandos en cualquier chat)
                        "discordInviteUrl": (
                            f"https://discord.com/oauth2/authorize?client_id={discord_app_id}"
                            "&integration_type=1&scope=applications.commands"
                        ) if discord_app_id else "",
                    },
                ),
            ],
            distribution=distribution,      # invalida la caché de CloudFront
            distribution_paths=["/*"],
        )

        # ==================================================================
        # Salidas
        # ==================================================================
        CfnOutput(self, "SiteUrl", value=site_url)
        CfnOutput(self, "LoginDomain", value=f"https://{login_domain}")
        CfnOutput(self, "UserPoolId", value=user_pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=user_pool_client.user_pool_client_id)
        CfnOutput(self, "ApiUrl", value=api_stage.url)
        CfnOutput(self, "DistributionId", value=distribution.distribution_id)
        CfnOutput(self, "PeyWebhookUrl", value=f"{api_stage.url}webhooks/pey",
                  description="Registra esta URL en portal.pey.mx > Desarrollador > engrane de tu API key")
        CfnOutput(self, "TableName", value=table.table_name)
        CfnOutput(self, "WorldsBucketName", value=worlds_bucket.bucket_name)
        CfnOutput(self, "NotificationsFrom", value=ses_from)
