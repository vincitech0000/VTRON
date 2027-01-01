# VYTRON mail acceptance evidence

Complete this record during the production mail acceptance test. Use test accounts and synthetic messages only. Never paste passwords, API tokens, private DKIM keys, or customer message bodies into this file or a ticket.

## Environment

- Release/image tag:
- Cluster and namespace:
- Test date/time (UTC):
- Stalwart version:
- Hosted mail domain:
- Stalwart hostname:
- DKIM selector:

## DNS checks

| Record | Expected | Observed | Result |
|---|---|---|---|
| MX | Mail host points to Stalwart hostname | | |
| SPF | One valid SPF TXT policy | | |
| DKIM | Published selector has a valid DKIM1 TXT key | | |
| DMARC | Valid _dmarc TXT policy | | |
| PTR | Mail public IP resolves to the mail hostname | | |

## TLS checks

| Endpoint | Expected | Observed certificate name/issuer/expiry | Result |
|---|---|---|---|
| SMTP submission TCP/465 | Trusted TLS certificate for mail hostname | | |
| IMAPS TCP/993 | Trusted TLS certificate for mail hostname | | |
| Web/JMAP HTTPS TCP/443 | Trusted TLS certificate for mail hostname | | |

## End-to-end messages

| Test | Evidence (message ID / timestamp / sanitized result) | Result |
|---|---|---|
| External provider -> hosted mailbox inbound delivery | | |
| Hosted mailbox -> external provider authenticated submission | | |
| Recipient confirms SPF, DKIM and DMARC pass | | |
| VYTRON webmail can authenticate and read test mailbox | | |
| Shared Inbox imports the message into the correct tenant | | |
| A second tenant cannot read the first tenant's mailbox/conversation | | |
| Attachment upload/download and size limits behave correctly | | |

## Recovery and operations

- Stalwart configuration and mail-data PVC backup completed:
- Restore drill performed into an isolated test namespace:
- Restored mailbox can authenticate and retrieve the test message:
- Mail queue, delivery failures and disk usage are monitored:
- SMTP port 25 reachability and provider rate/abuse controls verified:

## Sign-off

- Operator:
- Reviewer:
- Outstanding issues:
- Production mail activation approved (yes/no):
