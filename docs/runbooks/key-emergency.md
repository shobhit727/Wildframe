# Runbook: a studio key or a media role may be in the wrong hands

For the platform owner. No waiting time, no second approval. CloudTrail records each step. The script has been tested **only against an emulator (moto)**; none of this has run on AWS.

## Before

- `owner_principal_arns` is set and applied, so `wildframe-<env>-owner-emergency` and the `wildframe-<env>-key-emergency` function exist. Assume the role with MFA (`aws sts assume-role --serial-number ... --token-code ...`). Sessions from IAM Identity Center do not set `aws:MultiFactorAuthPresent`; list an IAM principal. With `media_account_enabled`, that principal also needs its own IAM permission for `sts:AssumeRole` on the role.
- Python with `boto3`, run from the repository: `python scripts/key_emergency.py --env <env> --invoke ...`. With `--invoke` the command runs in the function; the owner role can do nothing else. It cannot read, copy or delete files, lift a block or change a key policy.
- Anything else in this runbook is for an **account administrator** of the media account.
- Not covered by the role or the function: the replica keys (backup account) and the key of the `videos` bucket. An administrator of that account disables them (`aws kms disable-key`); the replica key policies let only the account root do it.

## Step 1: cut off access

Pick what fits. All take effect within seconds to minutes (AWS is eventually consistent).

| Command | Effect | Limit |
|---|---|---|
| `disable-key --studio ID` | No one, including our jobs, can encrypt or decrypt with the key. "The effect is almost immediate (subject to eventual consistency)" ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/unusable-kms-keys.html)). An administrator can reverse it (`aws kms enable-key`) | A transfer already running may finish. The replica key is separate |
| `revoke-sessions` | Credentials issued before now for every media role are refused, and presigned links signed with them ([AWS](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_revoke-sessions.html)) | A compromised pod can take a new session. Then disable the key or block the bucket |
| `block-bucket --bucket NAME` | Object reads, writes and deletes are refused for everyone except the re-encryption role. An administrator reverses it with `unblock-bucket` (without `--invoke`) | Intake, vault and review only. Not the replica, not `videos`. A `terraform apply` also removes the block |

## Step 2: a new key for new files

```bash
python scripts/key_emergency.py --env <env> --invoke replace-key --studio ID
```

It creates a key with the old key's policy, puts it into the intake, vault and review bucket policies, moves the alias `alias/wildframe-<env>-studio/<ID>`, and reads all four back. It does not disable the old key. Uploads already started keep the old key: abort and restart them.

If it ends with `NOT finished`, it names what still differs. **Run it again**: it reads what each bucket and the alias name now, and finishes with the key already in place instead of making another. Add `--new-key <ARN>` (printed by the failed run) to say which. A run within an hour of a finished replacement reports it and changes nothing; `--another` replaces again. If the reply is lost, the new key's ARN is also in the function's log group.

**Do not run `terraform apply` before this**, or it will put the old key back:

```bash
terraform state rm 'module.studio_key["ID"].aws_kms_key.this'
terraform import   'module.studio_key["ID"].aws_kms_key.this' <new key id>
terraform plan   # must not replace or delete a key
```

## Step 3: re-encrypt the files already stored

A new key does **not** change stored files, and neither does key rotation: earlier key material stays in use for what it encrypted ([AWS](https://docs.aws.amazon.com/kms/latest/cryptographic-details/rotate-customer-master-key.html)).

An account administrator does this step: the jobs lift locks, which the owner role cannot. To list the vault and review buckets from outside the VPC, the administrator's IAM principal must be in `owner_principal_arns` or `vault_lock_admin_arns`.

1. Keep the buckets blocked (step 1). If the old key is disabled, enable it (`aws kms enable-key`): re-encryption must decrypt with it.
2. Make the manifest. The Batch Operations manifest generator covers only the latest versions ([AWS](https://aws.amazon.com/blogs/storage/accelerating-amazon-s3-batch-operations-at-scale-with-on-demand-manifest-generation/)), so list every version yourself:

   ```bash
   aws s3api list-object-versions --bucket <bucket> --prefix <ID>/ \
     --query 'Versions[].[`<bucket>`,Key,VersionId]' --output text |
     python3 -c 'import sys,urllib.parse as u; [print(f"{b},{u.quote(k)},{v}") for b,k,v in (l.rstrip("\n").split("\t") for l in sys.stdin if l.count("\t") == 2)]' > manifest.csv
   aws s3 cp manifest.csv s3://<media logs bucket>/rekey/<bucket>.csv --sse AES256
   ```
3. Intake and review: run an S3 Batch Operations **Update object encryption** job on the manifest with the role `wildframe-<env>-media-rekey` and the new key's full ARN ([AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/batch-ops-update-encryption.html)). It moves no data and works for any object size.
4. The vault is locked, and that job fails on an object with a retention or legal hold ([AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/update-sse-encryption.html)). Run, in order, batch jobs with the same role: legal hold off; remove governance retention (bypass); update object encryption; legal hold on; retention again.
5. Check the completion reports, then disable the old key, and unblock as the administrator:

   ```bash
   python scripts/key_emergency.py --env <env> --invoke disable-key --key <old key ARN printed by replace-key>
   python scripts/key_emergency.py --env <env> unblock-bucket --bucket <bucket>
   ```

   Use `--key` here. `--studio` now means the new key.

The replica keeps its own key; the job does not replicate.

Step 3 has not been tried anywhere. The role has the permissions AWS lists for the three job types; whether they are complete is not verified. Rehearse it in staging before it is needed.

## Never, in an emergency

**Do not delete a key.** Every file under a deleted key is unreadable for ever. AWS enforces a waiting period of at least 7 days (at most 30) before deletion, during which it can be cancelled ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/deleting-keys.html)); our key policies require 30. Neither the owner role nor the function can schedule a deletion. Disabling is enough.
