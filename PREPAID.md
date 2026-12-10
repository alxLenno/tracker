# Prepaid balance checks

The dashboard's **Check balance now** requests two read-only Safaricom USSD queries:
`*144#` for airtime and `*544*44#` for data. Firmware first reads the registered
operator and rejects unsupported or unknown operators. There is no arbitrary
USSD input, purchase/menu-selection logic, PIN entry, or SMS inbox upload.

The SIM800L modem task serializes these checks with telemetry traffic and waits
until an outstanding telemetry batch is acknowledged before starting. Operator
responses can temporarily delay transmission; the GPS queue is enlarged to buffer
samples during the bounded queries. The query is requested on demand, with a
server-side 60-second cooldown. Offline requests can be delivered at the next
telemetry check-in within two minutes; later requests expire as unknown.

Commands use `t/<device>/a/balance`, replies `t/<device>/b/<request-id>`, and storage
acknowledgements `t/<device>/a/bal-<request-id>`. Device results retry until the
backend acknowledges their database commit. The broker allows each device to
publish only its own result topic. Replies must match an existing request for
that device; retained replies and unsolicited IDs are rejected.

The dashboard displays the operator's decoded reply and receipt timestamp.
Only explicit balance text is parsed into amounts. Menu prompts, unsupported
encoding, rejected commands, operator errors, and timeouts remain **unknown**.
Separate allowances are displayed as buckets, not added together. An operator
reply explicitly confirming zero is distinct from a failed query. The last
confirmed result survives later failed checks and is labelled with its age.
The percentage or balance is never inferred from an internet failure or local
byte counter. Phone numbers in replies are redacted for the public demo.

USSD requires cellular signalling service but not a GPRS internet session.
The dashboard's remote request and result still need the tracker's cloud link;
when that link is unavailable, it shows pending/expired checks and old confirmed
results rather than claiming live knowledge. Operator codes and response formats
may vary by prepaid plan, so live operator verification is required.
