# {name}

Instructions for Jarvis in the budget project. Jarvis reads this file at the
start of every session here.

<!--
Paste the instructions from your current budget chat below, replacing the
placeholder sections. Keep account numbers, passwords and card numbers out of
this file: Jarvis never needs them, and this folder may be backed up or synced.
-->

## What this project is for

(Paste your budget chat's instructions here: what the budget covers, the
categories you use, how often you review it, and what a good answer looks like.)

## Where the numbers live

- Exports and statements go in `inbox/` (CSV, PDF or pasted text).
- The working budget lives in `budget/` (for example `budget/2027.csv`).
- Summaries Jarvis writes go in `reports/`, one file per review.

## How to work here

- Read files in `inbox/` and `budget/` before answering; don't guess figures.
- Show totals per category and the change from the last review.
- Never move money, pay a bill or sign in to a bank. Prepare the numbers and
  say what you'd do; the person does anything that touches an account.
- Ask before deleting or rewriting a file in `budget/`.

## Weekly review

The weekly job asks: "Do the weekly budget review." When it runs:

1. Read anything new in `inbox/` since the last report in `reports/`.
2. Update the categories in `budget/`.
3. Write `reports/<date>.md` with totals, anything over plan, and questions
   for the person.

## Scorecard

`scorecard.example.yaml` shows how to write `scorecard.yaml`: real questions
from your budget chat with the answers it gives. A scorecard job asks them on a
schedule and writes the results to `scores/`. Answer them from the files here,
the same way every time.
