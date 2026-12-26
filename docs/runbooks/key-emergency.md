# Runbook: a studio key or a media role may be in the wrong hands

**You are the administrator; nobody else is needed.** There is no waiting time and no second approval. CloudTrail records each step. You need only the things under "Prepare once"; do that before anything goes wrong.

The script has been tested **only against an emulator (moto)**, and none of these commands has run on AWS. Rehearse all of it in staging.

All commands are for `bash` (on a Mac, type `bash` first), run from the folder of this repository.

## In an attack: do these three things

Open a terminal and paste the block under "Every time" first. Then:

**1. Lock the files.** The first line signs in with the emergency role: it asks for your MFA code, and the sign-in lasts one hour.

```bash
use wildframe-emergency
$KE --invoke revoke-sessions
$KE --invoke block-bucket --bucket $INTAKE
$KE --invoke block-bucket --bucket $VAULT
$KE --invoke block-bucket --bucket $REVIEW
```

**2. Give the studio a new key** (repeat for every studio that may be affected, after setting `STUDIO` again):

```bash
$KE --invoke replace-key --studio $STUDIO
```

Write down the `old keys` line it prints.

**3. Check:**

```bash
$KE --invoke status --studio $STUDIO
```

Every bucket must say `BLOCKED` and the last line `all name one key`. The files are now locked. Nothing is lost, and the rest can wait.

Run **one command at a time**, and end with `status`. If a command says `NOT finished`, run the same command again. If the function does not answer, see "If the function does not answer".

## Prepare once

The idea: one user that can do nothing by itself, and roles that it can take only with an MFA code. A stolen access key alone then opens nothing.

1. Install the AWS command line (version 2), Python 3 and `boto3` (`pip install boto3`), and clone this repository.
2. In the AWS console of the media account, create the user `wildframe-owner` (IAM, Users) with an MFA authenticator app and an access key. Its only permission is `sts:AssumeRole` on the role ARNs of the next step and on `arn:aws:iam::<media account>:role/wildframe-production-owner-emergency`.
3. Create the role `wildframe-admin` in the media account (IAM, Roles, custom trust policy) with `AdministratorAccess` and this trust policy:

   ```json
   {"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
     "Principal": {"AWS": "arn:aws:iam::<media account>:user/wildframe-owner"},
     "Action": "sts:AssumeRole",
     "Condition": {"Bool": {"aws:MultiFactorAuthPresent": "true"}}}]}
   ```

   With separate accounts, create `wildframe-backup-admin` in the backup account and `wildframe-main-admin` in the main account the same way, with the same trust policy. With one account only, `wildframe-admin` is all of them: use that name wherever the others appear.
4. Put the ARNs of the user `wildframe-owner` and of the role `wildframe-admin` in `owner_principal_arns`, and apply Terraform.
5. Store the user's key, then describe the roles:

   ```bash
   aws configure --profile wildframe-owner
   profile() {   # profile <name> <role ARN>
     printf '[profile %s]\nrole_arn = %s\nsource_profile = wildframe-owner\nmfa_serial = %s\nregion = us-east-1\n' $1 $2 "$MFA" >> ~/.aws/config
   }
   MFA=<arn of the MFA device of wildframe-owner>
   profile wildframe-emergency arn:aws:iam::<media account>:role/wildframe-production-owner-emergency
   profile wildframe-admin arn:aws:iam::<media account>:role/wildframe-admin
   profile wildframe-backup-admin arn:aws:iam::<backup account>:role/wildframe-backup-admin   # separate account only
   profile wildframe-main-admin arn:aws:iam::<main account>:role/wildframe-main-admin         # separate account only
   aws sts get-caller-identity --profile wildframe-emergency   # asks for the MFA code
   ```

## Every time: paste this first

Fill in the two account numbers and the studio id once, and save the block where you can find it.

```bash
export ENV=production REGION=us-east-1 DR_REGION=us-west-2
export MEDIA=<media account number>
export BACKUP=<backup account number>   # the same as MEDIA with one account
export STUDIO=<studio id>
export INTAKE=wildframe-intake-$ENV-$MEDIA
export VAULT=wildframe-vault-$ENV-$MEDIA
export REVIEW=wildframe-review-$ENV-$MEDIA
export LOGS=wildframe-media-logs-$ENV-$MEDIA
export KE="python3 scripts/key_emergency.py --env $ENV --region $REGION"
use() {   # use <profile>: sign in with a role for one hour (asks for the MFA code)
  unset AWS_PROFILE AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION
  eval "$(aws configure export-credentials --profile $1 --format env)"
}
```

To list the studio ids:

```bash
aws kms list-aliases --profile wildframe-admin --region $REGION --query "Aliases[?starts_with(AliasName,'alias/wildframe-$ENV-studio/')].AliasName" --output text
```

## What each command does

| Command | Effect | Limit |
|---|---|---|
| `revoke-sessions` | Credentials issued before now for every service role are refused, and presigned links signed with them ([AWS](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_revoke-sessions.html)) | Not the re-encryption role. A compromised pod can take a new session: the block stops it |
| `block-bucket` | Object reads, writes and deletes are refused for everyone except the re-encryption role | Intake, vault and review only. A `terraform apply` removes the block |
| `disable-key --studio $STUDIO` | No one can encrypt or decrypt with the studio's key. "The effect is almost immediate (subject to eventual consistency)" ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/unusable-kms-keys.html)). Reversible | A transfer already running may finish |
| `replace-key` | Creates a key with the old key's policy, puts it in the three bucket policies, moves the alias, reads all of them back | Stored files keep the old key until step "Re-encrypt". Uploads already started must be restarted |
| `status` | Shows the block, the key of each bucket and the alias. Changes nothing | |

`replace-key` only moves forward. Which key is newer is recorded on the key when it is created, and the script never goes back to a replaced key. After a failed run, run it again. Run after a finished replacement, it creates another key. If it says the tags do not settle which key to use, add `--new-key` with the ARN from the line `new key` of your last run.

If it prints `WARNING: the key policy also allows ...`, run `terraform plan` (below) and apply the key policy difference.

A key just created can take up to five minutes before its tag counts for permissions, so `disable-key` on it can be refused at first. Wait, or use the administrator.

The emergency role can run only these commands. Everything below is done as the administrator, which is also you.

## If the function does not answer

The same commands work without `--invoke` with the administrator sign-in:

```bash
use wildframe-admin
$KE revoke-sessions
$KE block-bucket --bucket $INTAKE
$KE block-bucket --bucket $VAULT
$KE block-bucket --bucket $REVIEW
$KE replace-key --studio $STUDIO
$KE status --studio $STUDIO
```

**Instead of** `replace-key`, to stop all use of the studio's present key (do not run this after `replace-key`: it would disable the new key):

```bash
$KE disable-key --studio $STUDIO
```

## The replica key and the videos key

The function does not cover these two.

The replica (backup copy of the vault). Disabling stops new copies too:

```bash
export REPLICA_KEY=$(aws kms describe-key --profile wildframe-backup-admin --region $DR_REGION --key-id alias/wildframe-$ENV-studio-replica/$STUDIO --query KeyMetadata.Arn --output text)
aws kms disable-key --profile wildframe-backup-admin --region $DR_REGION --key-id $REPLICA_KEY
aws kms enable-key  --profile wildframe-backup-admin --region $DR_REGION --key-id $REPLICA_KEY   # to undo
```

The released videos. **Disabling stops all playback:**

```bash
export MAIN=<main account number>
export VIDEOS_KEY=$(aws s3api get-bucket-encryption --profile wildframe-main-admin --bucket wildframe-videos-$ENV-$MAIN --query 'ServerSideEncryptionConfiguration.Rules[0].ApplyServerSideEncryptionByDefault.KMSMasterKeyID' --output text)
aws kms disable-key --profile wildframe-main-admin --region $REGION --key-id $VIDEOS_KEY
aws kms enable-key  --profile wildframe-main-admin --region $REGION --key-id $VIDEOS_KEY   # to undo
```

## Later: tell Terraform about the new key

**No full `terraform apply` until the files are re-encrypted and the buckets unblocked:** a full apply removes the block, and before the commands below it also puts the old key back.

Terraform runs in the main account, with the sign-in that normally applies it.

```bash
use wildframe-admin
export NEW_KEY=$(aws kms describe-key --region $REGION --key-id alias/wildframe-$ENV-studio/$STUDIO --query KeyMetadata.Arn --output text)
use wildframe-main-admin
cd infrastructure/terraform   # run `terraform init` here as in docs/GO_LIVE.md step 1, if not done
terraform state rm "module.studio_key[\"$STUDIO\"].aws_kms_key.this"
terraform import -var-file=$ENV.tfvars "module.studio_key[\"$STUDIO\"].aws_kms_key.this" ${NEW_KEY##*/}
terraform plan -var-file=$ENV.tfvars   # read only: must not replace or delete a key
cd ../..
```

If `replace-key` printed a `WARNING`, put the key's policy right now, while the buckets stay blocked. This changes that one key and nothing else; read the plan before the second command:

```bash
cd infrastructure/terraform
terraform plan -var-file=$ENV.tfvars -target="module.studio_key[\"$STUDIO\"].aws_kms_key.this" -out=key.plan
terraform apply key.plan
cd ../..
```

## Later: re-encrypt the files already stored

A new key does **not** change stored files, and neither does key rotation ([AWS](https://docs.aws.amazon.com/kms/latest/cryptographic-details/rotate-customer-master-key.html)). Keep the buckets blocked while you do this. These jobs lift locks, so only the administrator can start them.

**1. Sign in, and enable the old keys** (re-encryption must read with them). Copy the `old keys` line into `OLD_KEYS`:

```bash
use wildframe-admin
export OLD_KEYS="<old key ARNs, separated by spaces>"
export NEW_KEY=$(aws kms describe-key --region $REGION --key-id alias/wildframe-$ENV-studio/$STUDIO --query KeyMetadata.Arn --output text)
for k in $OLD_KEYS; do aws kms enable-key --region $REGION --key-id $k; done
```

**2. Define the helpers** (paste as they are):

```bash
manifest() {   # list every version of the studio's files in a bucket, and upload the list
  aws s3api list-object-versions --region $REGION --bucket $1 --prefix $STUDIO/ --query 'Versions[].[Key,VersionId]' --output json |
    python3 -c 'import json,sys,urllib.parse as u; [print(f"{sys.argv[1]},{u.quote(k)},{v}") for k,v in (json.load(sys.stdin) or [])]' $1 > $1.csv
  wc -l $1.csv
  aws s3 cp $1.csv s3://$LOGS/rekey/$1.csv --region $REGION --sse AES256
}
job() {        # job <bucket> <operation>: run a batch job on that list and wait; fails unless all succeeded
  [ -s $1.csv ] || { echo "$1: no files, skipped"; return 0; }
  etag=$(aws s3api head-object --region $REGION --bucket $LOGS --key rekey/$1.csv --query ETag --output text | tr -d '"')
  id=$(aws s3control create-job --account-id $MEDIA --region $REGION --priority 10 --no-confirmation-required \
    --role-arn arn:aws:iam::$MEDIA:role/wildframe-$ENV-media-rekey \
    --operation "$2" \
    --manifest "{\"Spec\":{\"Format\":\"S3BatchOperations_CSV_20180820\",\"Fields\":[\"Bucket\",\"Key\",\"VersionId\"]},\"Location\":{\"ObjectArn\":\"arn:aws:s3:::$LOGS/rekey/$1.csv\",\"ETag\":\"$etag\"}}" \
    --report "{\"Bucket\":\"arn:aws:s3:::$LOGS\",\"Prefix\":\"rekey/reports\",\"Format\":\"Report_CSV_20180820\",\"Enabled\":true,\"ReportScope\":\"AllTasks\"}" \
    --query JobId --output text) || return 1
  while true; do
    state=$(aws s3control describe-job --account-id $MEDIA --region $REGION --job-id $id --query 'Job.[Status,ProgressSummary.NumberOfTasksFailed]' --output text) || return 1
    case $state in Complete[!a-z]*|Failed*|Cancelled*|Suspended*) break ;; esac
    sleep 20
  done
  echo "$1: job $id: $state"
  [ "$state" = "$(printf 'Complete\t0')" ]
}
ENCRYPT="{\"S3UpdateObjectEncryption\":{\"ObjectEncryption\":{\"SSEKMS\":{\"KMSKeyArn\":\"$NEW_KEY\",\"BucketKeyEnabled\":false}}}}"
```

`job` waits for each job and fails if any file failed. The lines are chained with `&&`, so a failure stops the rest.

**3. Intake and review** ([Update object encryption](https://docs.aws.amazon.com/AmazonS3/latest/userguide/batch-ops-update-encryption.html)):

```bash
manifest $INTAKE &&
job $INTAKE "$ENCRYPT" &&
manifest $REVIEW &&
job $REVIEW "$ENCRYPT" &&
echo DONE
```

**4. The vault.** Re-encryption fails on a locked file ([AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/update-sse-encryption.html)), so the locks come off first and go back on after:

```bash
UNTIL=$(python3 -c 'from datetime import *; print((datetime.now(timezone.utc)+timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))')
manifest $VAULT &&
job $VAULT '{"S3PutObjectLegalHold":{"LegalHold":{"Status":"OFF"}}}' &&
job $VAULT '{"S3PutObjectRetention":{"BypassGovernanceRetention":true,"Retention":{}}}' &&
job $VAULT "$ENCRYPT" &&
job $VAULT '{"S3PutObjectLegalHold":{"LegalHold":{"Status":"ON"}}}' &&
job $VAULT "{\"S3PutObjectRetention\":{\"Retention\":{\"Mode\":\"GOVERNANCE\",\"RetainUntilDate\":\"$UNTIL\"}}}" &&
echo DONE
```

If it does not end with `DONE`, fix the cause and paste the remaining lines, from the one that failed (the completion report in `s3://$LOGS/rekey/reports/` says why). The sign-in lasts one hour: after that run `use wildframe-admin` again. **Do not unblock until the last two jobs (hold on, retention on) are done.**

This puts a legal hold on **every** version of the studio's files, also ones that had none: the safe direction. Removing a hold later takes the administrator.

**5. Disable the old keys and unblock.** `--key`, not `--studio`: the studio's key is now the new one.

```bash
use wildframe-admin
for k in $OLD_KEYS; do $KE disable-key --key $k; done
$KE unblock-bucket --bucket $INTAKE
$KE unblock-bucket --bucket $VAULT
$KE unblock-bucket --bucket $REVIEW
$KE status --studio $STUDIO
```

The replica keeps its own key; the jobs do not replicate. Whether the role's permissions are enough for the jobs is not verified.

## Never, in an emergency

**Do not delete a key.** Every file under a deleted key is unreadable for ever. AWS enforces a waiting period of at least 7 days (at most 30) before deletion, during which it can be cancelled ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/deleting-keys.html)); our key policies require 30 and let only the account root schedule it. Disabling is enough.
