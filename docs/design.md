# Design notes

## What stops a draft from being sent

Nothing in this repository opens an SMTP connection or calls
`users.messages.send`, and no tool exists that could ask it to. That is the
whole guarantee, and it is worth being precise about how strong it is.

Google has no drafts-only scope: `gmail.compose` covers drafts **and**
sending. So on Gmail the limit is enforced by this code, not by Google. The
same is true on IMAP — a
mailbox password is full access, including SMTP, whatever this client chooses
to do with it.

The practical consequence: a draft sits in Drafts until a human opens it and
presses send.

## Tools

`whoami`, `search_threads`, `get_thread`, `list_folders`, `create_draft`,
`delete_draft`.

On Gmail `whoami` asks the server which mailbox the credential opens instead of
trusting the local nickname, so a swapped credential is visible. On IMAP it logs
in and reports the configured address and login. It also reports what the server
process can do.

### Reading more than the inbox

`search_threads(query, max_results, folder)` without a `folder` reads the whole
mailbox except Trash and Spam, sent mail included. That is Gmail's own rule in
its own search box, and the IMAP side follows it by searching every folder
the server offers. Each result says in `folders` where it was found.

`folder` narrows the search to one place. It takes the name as `list_folders`
reports it, so `Gesendete Elemente`, `INBOX.Sent` and `Receipts` all work, and it
also takes `inbox`, `sent`, `drafts`, `trash`, `spam` and `archive`, which mean
the same thing on every mailbox whatever that mailbox calls them. Trash and
Spam are read only when named this way.

The names are worth having because no two of these servers agree. Sent is
`Gesendete Elemente` on a German Exchange server, `INBOX.Sent` on many IMAP hosts
and the label `SENT` on Gmail; Drafts is stored as `Entw&APw-rfe`, which is what IMAP's modified
UTF-7 does to `Entwürfe`. A server that supports SPECIAL-USE is asked which
folder is which; one that does not is matched by name.

`get_thread(thread_id, folder)` returns the whole conversation wherever its
parts are filed. On IMAP a thread is genuinely split: the question sits in
INBOX and the answer in Sent, and there is no thread id to tie them together,
only the Message-ID repeated in each reply's References. The results are
deduplicated by Message-ID and sorted oldest first, and each message reports
which folder it came from.

Trash and Spam are left out here too, but never silently. A reply missing from
a conversation changes what the conversation appears to say, so the answer
carries a `not_shown` line when there was something there, and `folder` reads
it. A thread that was thrown away whole is returned anyway: an empty answer for
an id that plainly exists would be worse than showing where it went.

Not every message has a Message-ID to be named by. A draft may have none, and
a mail can lose one on the way, so search names those by where they sit -
`INBOX.Trash:11`. An id in that shape is followed to its folder and read there
directly; searching for it as a header is what made a mail the trash plainly
held come back as nothing at all.

Each message lists what was attached to it — filename, type and size — without
any of it being downloaded. On IMAP that is the difference between 16 MB and
8 KB: the server is asked for the message's BODYSTRUCTURE, a few hundred bytes
describing its shape, and only the part holding the text is then fetched.
In one measurement during development, over 64 messages, the text came out
identical and the traffic fell from 23.9 MB to 140 KB (not reproducible from
this repository). Gmail does not have the problem: its API
sends an attachmentId in place of the bytes.

Images drawn inside a message are not listed. A newsletter is built out of
twenty of them and a signature carries a logo; listing those buries the one
file somebody meant to send.

`delete_draft(draft_id)` removes one draft and can touch nothing else. The id
is the one `create_draft` answered with or, on IMAP, the `INBOX.Drafts:23` form
that search reports for a draft without a Message-ID. What happens depends on
the mailbox.

On IMAP two checks stand in front of it: the id must be a UID in the Drafts
folder, and the server itself must flag that message as a draft. The draft is
then moved to the trash folder, with `MOVE` where the server has it, otherwise
with `COPY`, a `\Deleted` flag and `UID EXPUNGE`. A bare `EXPUNGE` is never
used, because it would also remove other messages already marked for deletion.
The draft can be restored from the trash until the trash is emptied. One known
gap: on a server with neither `MOVE` nor `UIDPLUS` the call ends in an error
only after the draft was already copied to the trash and flagged as deleted.

On Gmail the deletion is final, and the answer says so. Trashing there is
`users.messages.trash`, which needs `gmail.modify`; it was refused with a 403
when tried. `gmail.compose` grants `drafts.delete` and nothing gentler. Widening
the token to `gmail.modify` would let it reach all the real mail in the account,
which is the wrong trade for a draft.

`list_folders` reports every folder with how many messages it holds and whether
a search that names no folder reaches it. The count is what separates the one
folder worth reading from the twelve leaves Exchange invents.

`create_draft(body, to, subject, cc, bcc, reply_to_thread_id)` saves a
draft. Addresses are comma separated, and only `body` is required.

A reply goes to everyone the original reached, minus this mailbox itself,
with the original Cc kept as Cc. `reply_all=False` answers the sender alone,
and passing `to` explicitly replaces the whole list. The mailbox knows which
addresses are its own from `address` plus `aliases` in `accounts.json`.

Which message is being answered and where its recipients came from are both
decided out of headers nobody sees, and a wrong answer to either looks exactly
like a right one in the finished draft. So both come back with it: `answering`
names the message that was quoted, and `recipients_from` says whether the
address was given by hand, taken from the sender, or taken from a `Reply-To`
header. A `Reply-To` that points somewhere else than the sender adds a `check`
line, because a name written over a different address - a shared team mailbox
answering under one person's name - is the sender's own wording and not a
pairing made here.

Drafts, Trash and Spam are never answered. A draft written here carries the
References of the mail it answers, so a search for the thread finds it, and
being written today it is the newest message in that thread: the second reply
to a conversation would otherwise answer the first reply instead of the other
side. What is in Trash was thrown away and what is in Spam was never wanted;
neither is what a conversation is waiting on. Earlier drafts of the same
conversation are counted and reported in `also_in_drafts`; none is removed
automatically.

`attachments` takes paths to files on this machine. Each one is read, its
type guessed from its name, and carried inside the draft as a part of its own:
the text stays the body and the files sit beside it. One file may be 10 MB and
all of them together 20 MB, because the whole thing travels inside the APPEND
that stores the draft and again inside the mail when it is sent, and most
servers refuse anything over 25 MB. A file that is missing or too big stops
the draft before it is written rather than after. What went in comes back in
`attached`, with the size each file really had.

The subject of a reply is the original's, spelled the way it arrived. Doubled
spaces in it belong to whoever wrote them: tidying the subject would put a
line in the thread that nobody on either side ever wrote, and threading does
not depend on it - In-Reply-To and References decide that.

A reply also quotes the message it answers underneath the new text, the way
any mail client does. Without it the draft reads as a message out of nowhere,
and in a Drafts folder it looks exactly like a new mail: the threading headers
are invisible there, since only the recipient's client acts on them after
sending.

How a reply looks follows the mailbox, because each client has its own habit
and a draft should not look foreign next to the ones written by hand there.
That covers three things: the subject prefix (`Re:`, `AW:` on a German
Outlook), the markup, and the quote. `quote_style` is `inline` by default: one `>` per line under an
attribution, which is what Gmail and Roundcube write. `outlook_de`,
`outlook_en` and `outlook_es` mark nothing and instead draw a rule with the
original headers under it, printing the sender by name without the address,
which is what Outlook and OWA write.

`format` decides the part written: `text` by default, `html` for a mailbox
whose client composes in HTML, where the labels are bold and the rule is a
real `<hr>`. The body handed to `create_draft` is plain text either way, and
it is escaped on the way in.

Gmail drafts are `html` unless `body_format` says otherwise, and an inline
quote in HTML uses Gmail's own markup: a `div` of class `gmail_quote` holding
the attribution (`gmail_attr`) and a `blockquote` of class `gmail_quote`.
Gmail folds a quote behind its "..." only when it recognises it, and in a
plain-text draft it does not: the whole quote then shows as `>` lines, and
Gmail hard-wraps the text at about 70 characters when it is sent. The markup
was copied from replies written by hand in Gmail and compared raw.

The mail being quoted keeps its own markup, so a nested quote arrives with
the rule and the bold labels the other client drew. What gets embedded is the
content of its `<body>`, with `<script>`, `<style>`, `<head>` and the document
wrapper removed: a second `<html>` inside ours is not valid, and a `<style>`
would leak its rules over the whole draft. A mail with no HTML part, or one
too large to embed whole, is quoted as escaped text instead. It is a single part, never multipart/alternative, because a draft gets
edited by hand afterwards and two parts would drift apart.

For the inline style, `quote_intro` is that attribution line and takes
`{date}` and `{sender}`, so a German reply gets `Am {date} schrieb {sender}:`
and a Spanish one `El {date}, {sender} escribio:`. Pass a finished line and it
is used as is. `{sender}` is the author of the mail, not its `Reply-To`. The
default is English. `quote=False` leaves the quote out, and
the original is cut at 10,000 characters.

On Gmail a reply is refused when the conversation already holds a draft.
Gmail's web client reaches only one draft per conversation; a second one is
accepted by the API and then cannot be opened, edited or deleted in the
browser at all. Finish or discard the first one instead.

Gmail's thread search includes drafts, so `newer_than:30d -in:draft` is the
query that finds a real conversation to answer.

Pass `reply_to_thread_id` and the draft becomes a reply: the recipient and the
subject are taken from the newest message in that thread unless given
explicitly, and the draft carries `In-Reply-To` and `References` so the
recipient's client shows it under the original. Gmail additionally gets the
`threadId`, which is what makes the draft appear inside the conversation in
Gmail's own interface.

## Not implemented

Sending. Listing and editing drafts: a draft is written once, and changing one
means writing another and deleting the first.

### Reading the contents of an attachment

Considered and deliberately left out. Attachments are listed —
filename, type, size — and never opened. What the decision rested on is written
down here so it can be reopened without starting over.

Fetching the bytes is the easy half and is already most of the way built: the
part number and the encoding come out of `providers/structure.py` exactly as
they do for the text, so it is one more `BODY.PEEK[<n>]` on IMAP and one
`users.messages.attachments.get` on Gmail, which is what the `attachmentId`
sitting in the payload is for.

The hard half is that "read it" means something different for every type, and
a real mailbox
carries all of them:

- **PDF with a text layer** — a library such as `pypdf` extracts it. Worth
  doing first, and it covers most of what actually arrives: invoices, offers,
  letters.
- **Scanned PDF** — no text inside, only a picture of some. Needs OCR.
- **Technical drawings** — a CAD export may hold vector text that extracts
  cleanly, or none at all. The two cannot be told apart without opening it.
- **Images** — OCR, or handing the image to a model that can look at it.
- **Video** — nothing to read.

So the question is not how to fetch bytes, it is where to stop. The narrow
version — PDFs that already contain text, under a size cap, everything else
reported as unreadable and why — is worth building when something needs it.
OCR is a separate decision carrying its own dependencies. Claiming to read
attachments while quietly failing on half of them would be worse than the
honest list there is now.

## Token lifetime

While the Google app is in *Testing*, refresh tokens expire after 7 days and
`authorize.py` has to run again. Publishing to *In production* removes the limit
but requires a homepage URL and a privacy policy URL.

Reading that stops working abruptly is usually an expired token.

## IMAP account settings

```json
{
  "work": {
    "provider": "imap",
    "host": "imap.example.com",
    "port": 993,
    "user": "u123456@example.com",
    "folder": "INBOX",
    "address": "carmen.munoz@example.com",
    "aliases": [],
    "name": "Muñoz, Carmen",
    "quote_style": "outlook_de",
    "format": "html",
    "drafts_folder": "INBOX.Drafts"
  }
}
```

Only `host` and `user` are required besides `provider`. `folder` is where a
reply looks first and what `whoami` counts. `user` is the login, which on some
servers is not an address; `address` goes into the From header and defaults to
`user`. `aliases` are further addresses of this mailbox, so that reply-all does
not send it its own mail. `drafts_folder` overrides the Drafts folder, which is
otherwise found by the server's `\Drafts` flag or by name.

The IMAP query syntax is a subset of Gmail's: `from:`, `to:`, `subject:`,
`newer_than:7d`, `is:unread`. Anything else is a full-text search.

A new provider is one file in `providers/` implementing the methods in
`providers/base.py`.
