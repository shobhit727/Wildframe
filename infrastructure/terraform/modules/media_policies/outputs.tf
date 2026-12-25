output "bucket_policies" {
  description = "Bucket policy JSON for intake, vault, review and replica"
  value = {
    for name, statements in local.bucket_statements :
    name => jsonencode({ Version = "2012-10-17", Statement = statements })
  }
}

output "studio_key_policies" {
  description = "Key policy JSON per studio"
  value = {
    for id, statements in local.studio_key_policies :
    id => jsonencode({ Version = "2012-10-17", Statement = statements })
  }
}

output "replica_key_policies" {
  description = "Replica key policy JSON per studio"
  value = {
    for id, statements in local.replica_key_policies :
    id => jsonencode({ Version = "2012-10-17", Statement = statements })
  }
}

# Default encryption key of intake, vault, review and the replica. Nobody may use
# it, so an upload that names no key fails.
output "closed_key_policies" {
  description = "Administration-only key policy for the media and backup accounts"
  value = {
    for name, root in { media = local.media_root, backup = local.backup_root } :
    name => jsonencode({
      Version = "2012-10-17"
      Statement = [{
        Sid       = "Administration"
        Effect    = "Allow"
        Principal = { AWS = root }
        Action    = local.key_admin_actions
        Resource  = "*"
      }]
    })
  }
}

output "identity_policies" {
  description = "IAM policy JSON of the re-encryption role, the owner role and the key-emergency function"
  value = {
    for name, statements in local.identity_statements :
    name => jsonencode({ Version = "2012-10-17", Statement = statements })
  }
}
