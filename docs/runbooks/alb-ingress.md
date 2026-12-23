# Runbook: API load balancer (ALB)

The API is reached through an AWS Application Load Balancer. The AWS Load
Balancer Controller creates it from the chart's Ingress. Why this was chosen:
`docs/adr/0002-post-quantum-cryptography-migration.md`.

**Nothing here has been applied to an AWS account yet.** The steps were checked
only with `terraform validate` and `helm template`.

| Setting | Where |
|---|---|
| Certificate, TLS policy, WAF, logs, deletion protection, allowed addresses | `infrastructure/terraform/alb.tf`, passed to the controller as `IngressClassParams`. These override Ingress annotations |
| Host, path, health check, load balancer subnets | `ingress` in `infrastructure/helm/wildframe/values.yaml` |

## First installation

The EKS API has no public endpoint, so step 3 must run from inside the VPC. If it
runs elsewhere, Terraform cannot reach the cluster.

1. Run `terraform apply` with the default `alb_controller_enabled = false`. This
   creates the certificate request, IAM role, web ACL and log bucket.
2. Create the DNS records printed by
   `terraform output api_certificate_validation_records`. In Cloudflare, set them
   to "DNS only".
3. Set `alb_controller_enabled = true` and apply again. Terraform waits for the
   certificate, then installs the controller.
4. Make new pods wait until the load balancer sees them as healthy:
   `kubectl label namespace <namespace> elbv2.k8s.aws/pod-readiness-gate-inject=enabled`
5. Deploy the chart, then read the load balancer's address:
   `kubectl -n <namespace> get ingress api-gateway`
6. Point `ingress.host` at that address with a CNAME record. The host must equal
   `terraform output ingress_hostname`, or browsers reject the certificate.

If you change `public_subnet_cidrs` or `vpc_cidr_block`, change
`ingress.alb.sourceCidrs` too. Otherwise the NetworkPolicy blocks the load
balancer and every request returns 504.

## Checks after a change

Use OpenSSL 3.5 or later.

```bash
H=<host>
# Prints X25519MLKEM768. No output: the hybrid was refused.
openssl s_client -connect $H:443 -servername $H -groups X25519MLKEM768 </dev/null 2>/dev/null | grep 'Negotiated TLS1.3 group'
# Connects: older devices keep working.
openssl s_client -connect $H:443 -servername $H -tls1_2 </dev/null 2>/dev/null | grep 'Protocol'
# 301 to https.
curl -sI http://$H/api/ | head -3
```

The connection logs in the log bucket (`connection/`) name the key exchange of
every connection. The share with `X25519MLKEM768` is the post-quantum coverage.

## Putting Cloudflare in front

Do all of these in one change. Until 1 and 2 are done, anyone who finds the load
balancer's address can bypass Cloudflare.

1. Set `ingress_allowed_cidrs` in Terraform to Cloudflare's published ranges.
2. Turn on Authenticated Origin Pulls with our own certificate, and an ALB trust
   store in `verify` mode. The address list alone also admits other Cloudflare
   customers.
3. Set `ingress.alb.trustedProxyCidrs` in the chart to the same ranges. Without
   this, all clients behind one Cloudflare address share a rate limit.
4. Change the web ACL's `RateLimitPerIP` rule to read the forwarded address.

## Problems

| Symptom | Likely cause |
|---|---|
| Ingress has no address | `kubectl -n kube-system logs deploy/aws-load-balancer-controller`. Usually the IAM role, the subnets or the certificate |
| 502 now and then | gunicorn's `--keep-alive` is not above the ALB's idle timeout (`docs/TIMEOUT_ORDERING.md`) |
| 504 on every request | The NetworkPolicy does not list the load balancer's subnets |
| 403 with a WAF entry | A managed rule matched. Find it in log group `aws-waf-logs-wildframe-<environment>-api` before changing anything |
| 460 or 464 in the access log | The client gave up first, or used an unsupported protocol |

## Upgrading the controller

AWS patches the load balancer itself. The controller in our cluster is ours to
upgrade: check its releases monthly.

1. Compare the new version's `iam_policy.json` with the role in `alb.tf`, which
   is deliberately smaller.
2. Apply the new chart's CRDs by hand (`kubectl apply -f crds/`). Helm does not
   upgrade them.
3. Change `version` in `alb.tf` and apply. If the controller is down, existing
   traffic continues but new pods are not registered.

## Rollback and removal

- TLS policy: choose another accepted value of `alb_ssl_policy` and apply.
- Controller: put the previous `version` back and apply.
- Removal: deletion protection is on outside development. Turn it off first
  (`deletion_protection.enabled`), then delete the Ingress, wait until the load
  balancer is gone, and only then set `alb_controller_enabled = false`. In the
  other order the load balancer stays behind and must be deleted by hand.

## Cost

About $35 a month in `us-east-1` before traffic (prices read 2026-12-23): the
load balancer $16, three public IPv4 addresses $11, the web ACL with three rules
$8. Traffic adds $0.008 per LCU-hour and $0.60 per million requests, plus log
storage. AWS changes WAF pricing on 2027-02-01 to $0.01 an hour per protected
resource.
