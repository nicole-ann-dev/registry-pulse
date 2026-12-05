# S3 → Snowflake auto-loader (Lambda)

When a file lands under `events/` or `products/` in `registry-pulse-raw-nicole`, S3 invokes the
Lambda `registry-pulse-s3-loader`. It runs the COPY INTO from
[`05_copy_into.sql`](../snowflake/05_copy_into.sql) for that one file (`FILES = ('...')`) and logs
the file name and rows loaded to CloudWatch.

```
S3 PUT events/dt=2026-12-01/events.jsonl
  └─ S3 event notification (prefix events/, suffix .jsonl)
       └─ Lambda (python3.11, arm64)
            ├─ SSM Parameter Store: private key (SecureString), once per cold start
            └─ Snowflake as REGISTRY_PULSE_SVC (key-pair):
                 COPY INTO RAW_EVENTS ... FROM @S3_RAW_STAGE/events/ FILES = ('dt=2026-12-01/events.jsonl')
                   └─ Snowflake reads the file from S3 itself, with the stage's credentials
```

| File | What |
|---|---|
| `handler.py` | the function |
| `requirements.txt` | what goes into the zip (connector pinned to 4.8.1, see below) |
| `build.sh` | builds `dist/registry-pulse-s3-loader.zip` for Linux arm64 |
| `test_handler.py` | unit tests: `.venv/bin/python -m pytest infra/lambda -q` |

## Build

```bash
infra/lambda/build.sh      # -> infra/lambda/dist/registry-pulse-s3-loader.zip (~27 MB)
```

## AWS console setup (one time)

The CLI user `registry-pulse-dev` only has S3 access, so these steps use the console as an
admin. Region: **us-east-2 (Ohio)**, top right, for every step.

### 1. Private key in Parameter Store

1. Copy the key to the clipboard (nothing is printed):
   `pbcopy < ~/.snowflake/registry_pulse_rsa_key.p8`
2. Systems Manager → Parameter Store → **Create parameter**
   - Name: `/registry-pulse/snowflake/private_key`
   - Tier: **Standard** (free; 4 KB limit, the key is ~1.7 KB)
   - Type: **SecureString**, KMS key source **My current account**, key ID `alias/aws/ssm`
   - Value: paste, including the `-----BEGIN PRIVATE KEY-----` / `-----END PRIVATE KEY-----` lines
3. Create parameter. Then clear the clipboard: `pbcopy < /dev/null`.

### 2. Lambda function

Lambda → Functions → **Create function**

- Author from scratch, name `registry-pulse-s3-loader`
- Runtime **Python 3.11**, Architecture **arm64**
- Permissions: **Create a new role with basic Lambda permissions** (only allows writing CloudWatch logs)
- Create function

Then on the function page:

1. **Code** → Upload from → .zip file → `infra/lambda/dist/registry-pulse-s3-loader.zip` → Save.
2. **Code** → Runtime settings → Edit → Handler: `handler.lambda_handler` (the default
   `lambda_function.lambda_handler` will fail) → Save.
3. **Configuration → General configuration** → Edit → Memory **512 MB**, Timeout **2 min** → Save.
4. **Configuration → Environment variables** → Edit → Add `SNOWFLAKE_ACCOUNT` = the `account`
   value from `~/.snowflake/connections.toml` → Save. Everything else has defaults in `handler.py`.

### 3. Let the role read the key

Configuration → Permissions → click the role name (opens IAM) → Add permissions →
**Create inline policy** → JSON:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadSnowflakePrivateKey",
      "Effect": "Allow",
      "Action": "ssm:GetParameter",
      "Resource": "arn:aws:ssm:us-east-2:<AWS_ACCOUNT_ID>:parameter/registry-pulse/snowflake/private_key"
    }
  ]
}
```

Name it `read-snowflake-private-key`. No `kms:Decrypt` is needed: the AWS-managed `aws/ssm` key
lets any principal in the account decrypt through SSM. No S3 permission either: the Lambda never
reads the file, Snowflake does.

### 4. S3 triggers (two, one per prefix)

Function page → **Add trigger** → S3:

| | Trigger 1 | Trigger 2 |
|---|---|---|
| Bucket | `registry-pulse-raw-nicole` | `registry-pulse-raw-nicole` |
| Event types | All object create events | All object create events |
| Prefix | `events/` | `products/` |
| Suffix | `.jsonl` | `.json` |

Tick the recursive-invocation acknowledgement (no loop is possible: the function never writes to
S3) → Add. The console also adds the resource policy that lets S3 invoke the function.

## Check it

```bash
aws logs tail /aws/lambda/registry-pulse-s3-loader --since 15m --region us-east-2   # needs logs access
.venv/bin/python infra/snowflake/sf.py verify                                       # S3 vs Snowflake counts
```

Or in the console: function → Monitor → View CloudWatch logs. Each file logs one line like
`{"file": "events/dt=2026-12-01/events.jsonl", "status": "LOADED", "rows_parsed": 812, "rows_loaded": 812, "query_id": "..."}`.
In Snowflake, the queries carry `QUERY_TAG = 'registry-pulse-s3-loader'`.

## Updating the code

`infra/lambda/build.sh`, then Code → Upload from → .zip file. (Once the CLI user has
`lambda:UpdateFunctionCode` on this function, this becomes
`aws lambda update-function-code --function-name registry-pulse-s3-loader --zip-file fileb://infra/lambda/dist/registry-pulse-s3-loader.zip`.)

## Design choices

**Trigger: S3 event notification → Lambda, per file.** Loads land seconds after upload.
*Rejected:* a scheduled job running the full `05_copy_into.sql` (simpler, but up to one interval
of latency and a warehouse wake-up even when nothing arrived), and
**Snowpipe auto-ingest**, which is Snowflake's built-in answer (S3 → SQS → serverless COPY, no
Lambda to own) and what I'd pick at Babylist scale. Snowpipe needs our bucket to notify
Snowflake's SQS queue in Snowflake's AWS account, which may hit the same org-level cross-account
block that killed the storage integration, and building the Lambda shows the moving parts that
Snowpipe hides. Databricks equivalent: Auto Loader in file-notification mode.

**Idempotency comes from COPY's load history, not from the Lambda.** Snowflake records each
file loaded into each table (name + ETag, 64 days). S3 delivers notifications *at least once* and
Lambda retries failed async invocations twice, so the same file can arrive more than once; the
second COPY returns `LOAD_SKIPPED` with 0 rows. No DynamoDB "already processed" table needed.
Caveat: re-uploading a file with *changed* content gives it a new ETag, so it would load again
(duplicate rows for that day). Upload new days only, never regenerate and re-upload old ones.
Never add `FORCE = TRUE`. Databricks equivalent: `COPY INTO` on Delta also tracks loaded files.

**`FILES = (...)` instead of `PATTERN`.** One invocation loads exactly the file that arrived, so
the log line and the row count belong to that file, and concurrent invocations do not race over
the same files. The key is matched in full against a strict regex before it goes into the SQL,
so a crafted object name cannot inject SQL (COPY's FILES list cannot take bind variables).

**Private key in SSM Parameter Store (SecureString), read once per container.**
*Rejected:* environment variables (visible in the console and to anyone with
`lambda:GetFunctionConfiguration`), the zip (anyone who can download the code has the key), and
Secrets Manager ($0.40/secret/month, adds built-in rotation, which key-pair auth does not need:
rotation is `RSA_PUBLIC_KEY_2` in Snowflake). Caching in memory saves an SSM call per invocation;
after a key rotation, publish a new version (or change any setting) to force fresh containers.

**One Snowflake session per invocation, closed at the end.** Connecting costs ~1 s, and the
COPY takes longer than that anyway. *Rejected:* keeping a connection open across warm
invocations, which saves that second but means handling sessions that expired while the
container was frozen.

**Fail loudly.** `ON_ERROR = ABORT_STATEMENT` (as in `05`) and any exception propagates, so the
invocation shows as an error in CloudWatch metrics and Lambda retries it. Next step: an
on-failure destination (SQS) so a file that keeps failing isn't only in the logs.

**Packaging: cross-installed Linux wheels with uv, no Docker.** The connector has native code
(`cryptography`, `cffi`, nanoarrow), so the macOS wheels in `.venv` would crash on Lambda.
`uv pip install --python-platform aarch64-manylinux2014 --only-binary :all:` downloads the Linux
builds. *Rejected:* building inside the `public.ecr.aws/lambda/python:3.11` image (the most
faithful option, but needs Docker, which isn't installed) and a container-image Lambda (needs
ECR and Docker; worth it past the 250 MB zip limit, and we're at 65 MB unzipped).

**Connector pinned to 4.8.1 for Lambda (5.2.0 locally).** From 5.0 the connector publishes
only `manylinux_2_28` wheels (glibc ≥ 2.28). The `python3.11` runtime runs on Amazon Linux 2
(glibc 2.26), so 5.x would install but fail to import. 4.8.1 is the newest with
`manylinux2014` wheels. Moving to the `python3.12`+ runtime (Amazon Linux 2023, glibc 2.34) would
allow 5.x. The handler was tested against Snowflake with 4.8.1 before deploying.

**arm64 (Graviton).** About 20% cheaper per GB-second than x86_64, and every native dependency
has an aarch64 wheel. **512 MB memory**: Lambda gives CPU in proportion to memory, and importing
the connector and doing the TLS/JWT handshake is CPU-bound at cold start.

**No VPC.** Snowflake is reached over the public internet with TLS; inside a VPC the function
would need a NAT gateway (~$32/month) to get out. Private connectivity (PrivateLink) is a
Business Critical Snowflake feature.

**Least privilege.** The role can write its own logs and read one SSM parameter. It cannot read
the bucket: the stage's credentials (the read-only IAM user, see `../snowflake/README.md`) do that
inside Snowflake.
