# Signed media URLs. streaming-service signs each segment URL with the private
# half of this key pair (CLOUDFRONT_PRIVATE_KEY); CloudFront checks it with the
# public half. The private key never enters Terraform.

variable "playback_public_key_pem" {
  description = "RSA-2048 public key (PEM) that CloudFront checks signed media URLs with. Empty leaves the video distribution without URL signing."
  type        = string
  default     = ""
}

variable "playback_web_origins" {
  description = "Web origins allowed to fetch media cross-origin, for example https://app.example.com."
  type        = list(string)
  default     = []
}

resource "aws_cloudfront_public_key" "playback" {
  count       = var.playback_public_key_pem != "" ? 1 : 0
  name        = "wildframe-${var.environment}-playback"
  encoded_key = var.playback_public_key_pem
}

resource "aws_cloudfront_key_group" "playback" {
  count = var.playback_public_key_pem != "" ? 1 : 0
  name  = "wildframe-${var.environment}-playback"
  items = [aws_cloudfront_public_key.playback[0].id]
}

output "playback_key_pair_id" {
  description = "CLOUDFRONT_KEY_PAIR_ID for streaming-service."
  value       = one(aws_cloudfront_public_key.playback[*].id)
}

output "video_cdn_domain" {
  description = "CLOUDFRONT_MEDIA_DOMAIN for streaming-service."
  value       = aws_cloudfront_distribution.videos.domain_name
}
