# Runbook: a studio key or a media role may be in the wrong hands

For the platform owner. No waiting time, no second approval. CloudTrail records each step. The script has been tested **only against an emulator (moto)**; none of this has run on AWS.

## Before

- `owner_principal_arns` is set and applied, so `wildframe-<env>-owner-emergency` exists. Assume it with MFA (`aws sts assume-role --serial-number ... --token-code ...`). Sessions from IAM Identity Center do not set `aws:MultiFactorAuthPresent`; list an IAM principal.
- Python with `boto3`, run from the repository: `python scripts/key_emergency.py --env <env> ...`

## Step 1: cut off access

Pick what fits. All take effect within seconds to minutes (AWS is eventually consistent).

| Command | Effect | Limit |
|---|---|---|
| `disable-key --studio ID` | No one, including our jobs, can encrypt or decrypt with the key. "The effect is almost immediate (subject to eventual consistency)" ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/unusable-kms-keys.html)). Reversible with `aws kms enable-key` | A transfer already running may finish. The replica key is separate |
| `revoke-sessions` | Credentials issued before now for every media role are refused, and presigned links signed with them ([AWS](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_revoke-sessions.html)) | A compromised pod can take a new session. Then disable the key or block the bucket |
| `block-bucket --bucket NAME` | Object reads, writes and deletes are refused for everyone. `unblock-bucket` reverses it | Intake, vault and review only. Not the replica, not `videos`. A `terraform apply` also removes the block |

## Step 2: a new key for new files

```bash
python scripts/key_emergency.py --env <env> replace-key --studio ID \
  --bucket <intake> --bucket <vault> --bucket <review>
```

It creates a key with the old key's policy, puts it into the three bucket policies and moves the alias `alias/wildframe-<env>-studio/<ID>`. It does not disable the old key. Uploads already started keep the old key: abort and restart them.

**Do not run `terraform apply` before this**, or it will put the old key back:

```bash
terraform state rm 'module.studio_key["ID"].aws_kms_key.this'
terraform import   'module.studio_key["ID"].aws_kms_key.this' <new key id>
terraform plan   # must not replace or delete a key
```

## Step 3: re-encrypt the files already stored

A new key does **not** change stored files, and neither does key rotation: earlier key material stays in use for what it encrypted ([AWS](https://docs.aws.amazon.com/kms/latest/cryptographic-details/rotate-customer-master-key.html)).

1. Keep the buckets blocked (step 1). If the old key is disabled, enable it: re-encryption must decrypt with it.
2. Run an S3 Batch Operations **Update object encryption** job over `<ID>/` in intake and review, with the role `wildframe-<env>-media-rekey` and the new key's full ARN ([AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/batch-ops-update-encryption.html)). It moves no data and works for any object size.
3. The vault is locked, and the job fails on an object with a retention or legal hold ([AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/update-sse-encryption.html)). Run, in order, batch jobs with the same role: legal hold off; remove governance retention (bypass); update object encryption; legal hold on again. The default retention does not return by itself: set it again with a retention job.
4. Check the completion reports, then disable the old key and unblock.

The replica keeps its own key; the job does not replicate. Include every object **version**: an old version stays under the old key.

Step 3 has not been tried anywhere. Rehearse it in staging before it is needed.

## Never, in an emergency

**Do not delete a key.** Every file under a deleted key is unreadable for ever. AWS enforces a waiting period of at least 7 days (at most 30) before deletion, during which it can be cancelled ([AWS](https://docs.aws.amazon.com/kms/latest/developerguide/deleting-keys.html)); our key policies require 30. The owner role cannot schedule a deletion. Disabling is enough.
