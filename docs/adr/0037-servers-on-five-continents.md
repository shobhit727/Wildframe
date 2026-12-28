# 0037. Servers on five continents, customer data stays in its zone

Status: **Accepted** for five continents (the owner's decision). The rules below are
the design made for it. The host is a proposal until the owner opens the account.
Nothing is built.

Date: 27 December 2026

## Context

The owner, 27 December 2026: "We can't have data centers only in India. We need
data centers in 4 other continents of the world." The plan should hold even when
rules change. Today every service has one database and nothing knows where a
customer belongs.

Countries ask for different things. India's rules keep records for at least one
year from 13 May 2027
([DPDP Rules 2025](https://www.meity.gov.in/static/uploads/2025/11/53450e6e5dc0bfa85ebd78686cadad39.pdf),
rule 8(3)); US law limits how long viewing records are kept
([18 U.S.C. 2710](https://www.law.cornell.edu/uscode/text/18/2710)); the EU limits
sending data to other countries
([EDPB Guidelines 05/2021](https://edpb.europa.eu/system/files/2023-02/edpb_guidelines_05-2021_interplay_between_the_application_of_art3-chapter_v_of_the_gdpr_v2_en_0.pdf)).
One worldwide store cannot follow all of them. One store per zone can.
This record describes the design; it is not legal advice.

## Decision

1. **Zone and site are separate.** Every account has a zone (IN, US, EU, UK, AU,
   BR). A table says which site stores which zone. When a rule changes, a row
   changes and the customers it concerns are moved (rule 13). The code stays.
2. **How an account gets its zone.** At sign-up the customer states the country of
   residence. If the card's country differs, the account is checked or moved. Where
   somebody is right now only decides which titles play
   ([ADR-0034](0034-viewers-whose-country-is-hidden.md) for hidden countries).
   Countries without a zone cannot sign up yet.
3. **Three kinds of data.** Shared everywhere: titles, pictures, films, prices,
   licences. Only at home: everything about a person, and logs with a user or an
   address. Totals only: views per title, payouts and load leave a zone as sums.
4. **No copies between zones**, and no store of all customers. Sign-in asks the
   site of the visitor's country. Every failed sign-in shows the same message and
   the same choice of country, so it never tells whether an address exists. This
   also covers travellers.
5. **Every site stands alone:** its own signing keys, databases, Redis, events,
   search, secrets and payment keys. Losing one does not open or stop another. Only
   three paths join the sites: the catalogue copy out, totals in, and changes by
   studios to the site that writes the catalogue.
6. **One writer for the catalogue.** Every site has a read copy, raises its own
   change events from it and builds its own search index. A removed title must
   disappear from search and caches at every site. Not copied: reviews, data
   requests, contacts of rights holders, records with a person in them, payouts.
7. **Studio users have a home zone too.**
8. **Second copy inside the same legal area.** The place of backups and logs is
   always set explicitly and enforced by policy.
9. **R2 holds films, pictures and website files**, no customer backups or logs.
10. **Managed services hold customer data only if the host's contract promises the
    storage place.** Anything else we run ourselves at the site.
11. **Per-zone settings:** keeping times, age of a child, a parent's consent, use of
    viewing history for minors, legal hold.
12. **Staff access is per case** (support or an incident): it needs a ticket, shows
    one customer, is logged and ends by itself. No lists and no exports.
13. **Moving a customer** between zones is a tool: export, import, compare, then
    delete the old copy or lock it where records must be kept.

Outside companies that handle customer data are named exceptions: payments
(Stripe), mail, and Cloudflare, which sees requests in passing.

## Sites

| Zone | Site | Second copy |
|---|---|---|
| IN | Mumbai | Delhi |
| US | Virginia | Iowa |
| EU, UK | Frankfurt | Netherlands |
| AU | Sydney | Melbourne |
| BR | Sao Paulo | Across the zones of Sao Paulo |

The first four serve the launch markets. Sao Paulo is the fifth continent; it
opens when South America opens (the owner, 27 December 2026). London can be added for UK: a new site, a changed row
and a move of the UK customers.

## Host

Proposed: Google Cloud, checked on 27 December 2026. It offers Kubernetes, PostgreSQL and
Redis at all five places, and its
[terms](https://cloud.google.com/terms/service-terms) promise storage in the chosen
region for the services on
[this list](https://cloud.google.com/terms/data-residency): PostgreSQL (Cloud SQL),
servers and disks, Memorystore for Redis, storage and logs. Kubernetes itself is
covered only in part, so no customer data goes into cluster settings. Managed Kafka
and Valkey are not on it, so Kafka runs on our own servers and Redis is Memorystore
for Redis. There is no managed Elasticsearch from Google; search runs on our own
servers.

- DigitalOcean has no place in South America or Africa.
- Azure has all places, but its
  [PostgreSQL page](https://learn.microsoft.com/en-us/azure/postgresql/flexible-server/overview)
  blocks new two-zone set-ups in several of them at the moment.
- For Akamai and Vultr we found no contract promise about the storage place.
- AWS has all five places too. The owner asked for a comparison before the host is
  chosen; it is open. Until then no new AWS work
  ([ADR-0036](0036-cloudflare-storage-delivery-protection.md)).

The services stay on plain Kubernetes, PostgreSQL, Redis and Kafka, so the host can
be changed.

## Consequences

- Real work before a second site opens: zones in accounts and tokens, the catalogue
  split, sign-in across sites, per-zone settings, payments per site. The steps Z1 to
  Z8 are in [`PLAN.md`](../../PLAN.md).
- Until the site of a zone is open, no real customer of that zone is taken on; tests
  use test data only.
- Every site costs money from the day it opens, so sites open shortly before their
  market does.
- A customer whose home site is down cannot sign in until it is back or its second
  copy takes over.
