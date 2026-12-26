# ADR-0028: Storage for media files: buckets, keys and policies

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-25 |
| Implementation | Terraform only (`infrastructure/terraform/media_*.tf`, `studio_keys.tf`, `modules/`). Never applied. No service uses these buckets yet. |

## Context

Contracted studios deliver large master files from a browser ([ADR-0016](0016-contracted-studios-and-creators-only.md)). They need storage of their own, apart from the released streaming files.

## Decision

| Bucket | Written by | Read by | Route | Default rules |
|---|---|---|---|---|
| intake | browser, through presigned part links of the signer role | check job | internet | emptied after 7 days, unfinished uploads aborted after 7 days |
| vault | check job | check and encode jobs | S3 VPC endpoint | versioned, Object Lock (governance, 30 days, legal hold after approval), replicated to `dr_region` |
| review | encode job | preview and promotion | S3 VPC endpoint | versioned, unfinished uploads aborted |
| videos (existing) | pipeline and promotion | CloudFront | CDN | unchanged, plus deny rules |

- **One KMS key per studio** (`studio_ids`), with a separate replica key. Objects live under `<studio id>/`, and only that studio's key is accepted there. Key policies allow the working roles only, through S3, for that prefix. Bucket keys are off so that the encryption context names the object.
- **Accounts.** `media_account_enabled` puts intake, vault, review and their keys in a second AWS account; `backup_account_role_arn` puts the replica in a third. Both default to one account.
- **Roles.** Pods take a main-account role through EKS Pod Identity and assume a media-account role. No static keys.
- **Audit.** S3 server access logs and a CloudTrail trail (management events, and data events of the media buckets). The trail does not record the log buckets, so there is no loop.
- **Node volumes.** EBS encryption by default is on.
- **Owner emergency role** (`owner_principal_arns`, MFA required): disable or replace a studio key, block a bucket, revoke role sessions, show the state. No waiting time and no second approval. See [the runbook](../runbooks/key-emergency.md). The role can only call one Lambda function (`scripts/key_emergency.py`), and explicitly denies itself everything else, so a bucket or key policy that names it grants nothing. The function holds the permissions; a caller chooses a command and a studio or bucket, not a policy. Reading, copying, deleting, lifting a block, changing locks and re-encrypting stored files take an account administrator.
- **Administrators.** Key administration is delegated to the account root of the account that holds the keys. Create the media account before real files are stored.
- **Encode.** The pod identity association of the encode role must name the job dispatcher's service account only, never the pod that runs the encoder.

## Multipart uploads and the deny rules

A multipart upload names its key once: "you don't need to specify the encryption parameters in each UploadPart request" ([UploadPart](https://docs.aws.amazon.com/AmazonS3/latest/API/API_UploadPart.html)). A rule that requires the header would refuse every part. Both usual ways to write it do:

- `"Null": {key: "true"}` matches a request without the header;
- `StringNotLikeIfExists` in a Deny also matches it: "the request is still denied even if the condition key is not present" ([IfExists](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_condition_operators.html)). A negated operator without `IfExists` matches a missing key too.

So each rule denies only a header that is **present and wrong**: `"Null": {key: "false"}` together with `StringNotEquals`. A request with no header falls to the bucket's default encryption, and the default key of intake, vault, review and the replica is one that **no principal may use**. An upload created without a key therefore fails in KMS instead of landing under a shared key. The upload service must send `ServerSideEncryption=aws:kms` and the studio key ARN on `CreateMultipartUpload`, and the check job must reject an object whose key is not the studio's. Neither exists yet.

The same approach elsewhere:

- `s3:signatureAge` (15 minutes) applies to each presigned request's own signature ([SigV4 keys](https://docs.aws.amazon.com/AmazonS3/latest/developerguide/bucket-policy-s3-sigv4-conditions.html)), so parts are signed in batches as the upload goes.
- Write-once on the vault uses `s3:ObjectCreationOperation`, which leaves `CreateMultipartUpload` and `UploadPart` ([conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)). `CopyObject` cannot write to the vault: use `UploadPartCopy` and a completion with `If-None-Match`.
- The VPC-only rule exempts the replication role by ARN: replication uses a role and not the VPC endpoint ([replication troubleshooting](https://repost.aws/knowledge-center/s3-troubleshoot-batch-replication-fail)). It covers object actions only, so Terraform can still manage the buckets.
- Object Lock needs `Content-MD5` or a checksum algorithm on uploads ([Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock-managing.html)). The AWS SDKs send one by default. It is on the vault and replica only, so browsers are not affected.

## Consequences

- A bucket policy is limited to 20 KB, about 27 studios with 36-character ids. Terraform keeps 1 KB of it free for the emergency block and fails a plan above that; the next step is S3 access points per studio.
- The audit bucket's Object Lock is in governance mode: it does not protect against someone with `s3:BypassGovernanceRetention`, such as a full administrator of that account, who can delete or shorten the trail's files within the 365 days. Compliance mode would prevent that for everyone, the root included, but the files could not be removed for 365 days (storage is paid, test accounts cannot be cleaned up) and files already written keep their mode. Not changed; the owner decides.
- Adding a studio is a Terraform change.
- `UpdateObjectEncryption` is denied except to the re-encryption batch role, which therefore may also read the objects, blocked buckets included. Only S3 Batch Operations can assume it, when an administrator passes it to a job. Risk: a role that reads all three buckets and writes to the log bucket could be used to copy files there; its policy denies copy requests.
- A replacement key is tagged `Replaces` with the key it replaces. That tag alone decides which of two keys is newer.
- The bucket policy has no locking: run one emergency command at a time and check with `status`.
- Only the account root may schedule the deletion of a studio key; disabling is reversible and open to administrators. The deletion window must be 30 days (AWS allows 7 to 30). Terraform refuses to destroy a studio key, so removing a studio is a deliberate manual step.
- Key administrators can still rewrite a key policy; CloudTrail records it.
- Not proven without an AWS account: S3's handling of these conditions across a real multipart upload, the closed default key refusing a header-less upload, replication with the VPC rule, enforcement of a signed `Content-Length`, cross-account KMS, Pod Identity, the emergency function's permissions and the permissions of the batch jobs.

## Rejected

- One shared key with the studio in the encryption context: one studio could not be stopped on its own.
- Compliance mode for Object Lock: an ordered deletion would be impossible.
- A second bucket for released output: `videos` already serves CloudFront.
