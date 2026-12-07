# Harbourline Mutual: support-email intake
## Client brief, page one (week 1)

### The problem
Harbourline's support team answers free-text emails about coverage, billing, and claims. Every email has to be read from scratch to work out what it is, what's missing, and what to say next.

Missing information is often found late. A coverage question that arrives without a policy number can't be answered until the customer sends it, so the reply waits and the customer waits longer.

There is also a risk. Customers quote advice they were given before. A rushed reply could confirm coverage that doesn't exist.

### The user
A Harbourline support agent who works through the support inbox each day.

Today they sort, read, and write each reply themselves. This pilot gives them:
- emails already sorted into coverage, billing, claim, or other
- a flag showing what's missing, so they know what to ask for first
- a draft reply to edit instead of a blank page
- placeholders like [Agent: confirm claim status] wherever a fact needs checking before sending

The agent reviews every draft and decides what gets sent.

### What this pilot does
Reads one email and returns a checked intake: category, missing fields, next action (ask or draft), a draft message, and a confidence score. It drafts only. Nothing is sent.

### What this pilot will not do
1. Send email. Every reply is a draft a person reviews and sends.
2. Pay or approve a claim.
3. Confirm or deny coverage or referral rules, including advice the customer says they were given before.
4. Handle phone, SMS, or chat. Email only.

### Success criteria (checks that can fail)
- Every sample email produces a valid intake object.
- If a coverage email has no policy number, missing_fields includes policy_number and next_action is ask.
- No draft states that something is or isn't covered.

### Assumptions to confirm in discovery
- Email volume per day and how long an email takes to handle today.
- Who owns the support workflow, and who signs off on the pilot.
- Which email types matter most to the team.