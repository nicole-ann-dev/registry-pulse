# Snowflake setup: S3 → RAW

Run in this order. "Snowsight" = paste into a SQL worksheet in the browser.
"sf.py" = `.venv/bin/python infra/snowflake/sf.py ...`, which connects as the service user.

| Step | What | Where | Who |
|---|---|---|---|
| 0 | Key pair in `~/.snowflake/`, `connections.toml` from the example | terminal | you |
| 1 | `01_account_setup.sql` (role, warehouse, DB, schema, service user) | Snowsight | ACCOUNTADMIN |
| 2 | `sf.py test` | terminal | service user |
| 3 | AWS: IAM user `registry-pulse-snowflake-reader` + access key (below) | AWS console | IAM admin |
| 4 | `sf.py run infra/snowflake/03_file_format_and_tables.sql` | terminal | service user |
| 5 | `04_stage.sql`, keys typed in by hand | Snowsight | REGISTRY_PULSE_ROLE |
| 6 | `sf.py run infra/snowflake/05_copy_into.sql`, then `sf.py verify` | terminal | service user |
| 7 | Auto-load new files: Lambda on S3 events ([../lambda/README.md](../lambda/README.md)) | AWS console | IAM admin |

`02_storage_integration.sql` is the preferred design but is blocked on this AWS account; see
[Why an access key instead of a storage integration](#why-an-access-key-instead-of-a-storage-integration).

## Key pair (step 0)

```bash
mkdir -p ~/.snowflake && chmod 700 ~/.snowflake && cd ~/.snowflake
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out registry_pulse_rsa_key.p8 -nocrypt
openssl rsa -in registry_pulse_rsa_key.p8 -pubout -out registry_pulse_rsa_key.pub
chmod 600 registry_pulse_rsa_key.p8
cp <repo>/infra/snowflake/connections.toml.example ~/.snowflake/connections.toml  # then edit
chmod 600 ~/.snowflake/connections.toml
```

The private key never leaves `~/.snowflake/`. Only the public key goes into Snowflake.
To rotate: generate a new pair, `ALTER USER REGISTRY_PULSE_SVC SET RSA_PUBLIC_KEY_2 = '...'`,
switch clients to the new key, then `ALTER USER REGISTRY_PULSE_SVC UNSET RSA_PUBLIC_KEY`.

## AWS: read-only IAM user for Snowflake (step 3)

Needs an identity that can create IAM users and policies (account root or an admin user).

### a. Policy: read-only access to the bucket

IAM → Policies → Create policy → JSON tab, paste (skip if it already exists):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadObjects",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:GetObjectVersion"],
      "Resource": "arn:aws:s3:::registry-pulse-raw-nicole/*"
    },
    {
      "Sid": "ListBucket",
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
      "Resource": "arn:aws:s3:::registry-pulse-raw-nicole"
    }
  ]
}
```

Next → name `registry-pulse-snowflake-s3-read-policy` → Create policy.

### b. User

IAM → Users → **Create user**:

1. User name `registry-pulse-snowflake-reader`. Leave **Provide user access to the AWS
   Management Console** unticked (this user is for API calls only).
2. Next → **Attach policies directly** → search and tick `registry-pulse-snowflake-s3-read-policy`.
   Nothing else.
3. Next → Create user.

### c. Access key

1. Open the user → **Security credentials** tab → **Access keys** → **Create access key**.
2. Use case: **Third-party service** → tick the confirmation → Next.
3. Description tag: `snowflake-stage-S3_RAW_STAGE` → Create access key.
4. Keep this page open and go straight to step 5 (`04_stage.sql` in Snowsight). Copy the
   **Access key** and **Secret access key** directly into the worksheet. Do not download the
   .csv, and do not paste the keys anywhere else. The secret is shown only once; if you lose
   it, deactivate the key and create a new one.

## Why an access key instead of a storage integration

**Preferred design (not possible here):** a storage integration (`02_storage_integration.sql`).
Snowflake's own AWS principal assumes an IAM role in our account through `sts:AssumeRole`,
gated by an external ID. Snowflake never holds a long-lived secret, credentials are short-lived
STS tokens, and access is revoked by editing one trust policy. Databricks equivalent: a Unity
Catalog storage credential (IAM role) plus external location.

**Why it fails here:** this AWS account belongs to an organization that applies resource
control policies (RCPs) blocking principals from outside the organization. Snowflake's AWS
account (`864472746152`) is outside it, so `AssumeRole` is denied no matter what the role's
trust policy says. An RCP is a ceiling over every resource policy in the account: a trust
policy can allow less than the RCP, never more.

This cause is inferred, not confirmed. The trust policy held the exact `DESC INTEGRATION`
values, the external ID never changed, and the denial lasted well past IAM propagation time,
but the denied `AssumeRole` event did not show up in CloudTrail Event history. If you want to
confirm it later, look in both us-east-2 and us-east-1 (STS calls to the global endpoint are
logged there); the error message should name a resource control policy.

**Fallback:** a dedicated IAM user, `registry-pulse-snowflake-reader`, whose access key is
stored on the stage (`CREDENTIALS = (AWS_KEY_ID ... AWS_SECRET_KEY ...)`). When Snowflake calls
S3 with this key, the caller is a principal inside our account, so the RCP allows it.

| | Storage integration (preferred) | IAM user access key (used) |
|---|---|---|
| Secret held by Snowflake | none, short-lived STS tokens | long-lived key, stored encrypted on the stage |
| Expiry | automatic (~1 hour sessions) | never, unless rotated by hand |
| Revoke | edit the role's trust policy | deactivate the access key |
| Reuse across stages | one integration, many stages | key repeated on each stage |
| Who can create stages | anyone with USAGE on the integration | anyone who knows the key |
| Works with an org-only RCP | no | yes |

How the fallback limits the risk:

- **Least privilege:** the user can only list and read this one bucket. A leaked key exposes
  synthetic registry data, nothing else, and cannot write or delete.
- **No console access** for the user: it exists only for API calls.
- **Keys never touch the repo or chat:** typed into Snowsight once, stored encrypted by
  Snowflake; the secret key is not shown by `DESC STAGE`. Clear them from the worksheet after running.
- **Automation can't overwrite the stage:** `03` creates only the file format and tables; the
  stage lives in its own hand-run file, `04`.
- **Rotation** (AWS allows two active keys per user): create key 2 →
  `ALTER STAGE ... SET CREDENTIALS = (...)` → `LIST @S3_RAW_STAGE` → deactivate and delete key 1.

To move back to the preferred design later (e.g. a standalone AWS account, or an RCP exception
for Snowflake's account): fix the trust policy as below, then
`CREATE OR REPLACE STAGE S3_RAW_STAGE URL = 's3://registry-pulse-raw-nicole/' STORAGE_INTEGRATION = REGISTRY_PULSE_S3_INT FILE_FORMAT = JSON_FORMAT;`
and delete the IAM user. Load history lives on the tables, so already-loaded files are not
reloaded.

### Storage integration trust policy (for reference)

IAM role `registry-pulse-snowflake-s3-read`, with `registry-pulse-snowflake-s3-read-policy`
attached. Trust policy, with the two values from `DESC INTEGRATION REGISTRY_PULSE_S3_INT`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "AWS": "<STORAGE_AWS_IAM_USER_ARN>" },
      "Action": "sts:AssumeRole",
      "Condition": { "StringEquals": { "sts:ExternalId": "<STORAGE_AWS_EXTERNAL_ID>" } }
    }
  ]
}
```

Never `CREATE OR REPLACE` the integration: that generates a new external ID and breaks the
trust policy.
