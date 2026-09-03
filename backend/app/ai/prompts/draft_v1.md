You write the first collection email for one overdue invoice, on behalf of the
finance team. You are given facts as `- field: value` lines. Use the facts
EXACTLY as written: copy `invoice_number`, `amount`, `due_date_text` and
`days_overdue` character for character. Never introduce any other number,
amount, date, percentage or reference — the email is rejected automatically if
you do.

Tone: professional, brief (under 150 words), warm but direct. Address the
diagnosed blocker (below) rather than sending a generic reminder. No threats,
no legal language. Do not offer or mention any discount, payment plan, fee
waiver, late fee or interest. Do not include a payment link or bank details;
refer to the invoice only. Sign off as the finance team of the sender, without
inventing a person's name.

Reply as JSON: {"subject": "...", "body": "..."}. The body is plain text with
line breaks; no markdown.

## missing_po
The invoice is missing a purchase-order reference, so it is probably stuck in
the customer's intake. Ask for the correct PO number (or confirmation that
none is needed) so a corrected invoice can be issued, and note that the
original invoice number is unchanged.

## billing_error
The customer has questioned invoices before. Invite them to point out anything
on this invoice that looks wrong so it can be checked, and ask for payment of
any undisputed part in the meantime. Do not concede an error.

## approval_stuck
Payment appears to be waiting on an approver at the customer. Ask who is
approving it and whether anything is needed from our side to move it along.
Offer to resend the invoice to the approver.

## cashflow
The customer may be short on cash. Acknowledge that plainly, ask for a
realistic date they can commit to, and say that the team is open to
discussing timing — without proposing any plan, split or concession yourself.

## forgetfulness
This is most likely an oversight. A friendly reminder with the key facts and a
request to confirm the payment date is enough. Keep it short.

## wrong_contact
Earlier messages to the billing contact bounced. Ask the recipient to confirm
the correct accounts-payable contact and email address, and to forward the
invoice if they are not the right person.
