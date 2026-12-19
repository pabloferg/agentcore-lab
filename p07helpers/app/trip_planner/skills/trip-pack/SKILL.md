---
name: trip-pack
description: How to research and write a multi-day trip plan ("trip pack") as files in the workspace, with one helper per place and prices converted by the currency helper. Use it for any request to plan a trip of more than one day or more than one place.
---

# Trip pack

A trip pack is a folder of plain Markdown files that someone can read before a trip.

## 1. Understand the request

Note the places, the number of days, the dates if given, the home currency (ask yourself: which currency did
the person use? If none, use EUR), and any likes, needs or budget they mention. If the request is missing
something you can't sensibly assume, write your assumption down in `plan.md` instead of stopping.

## 2. Make the folder and the to-do list

Folder: `/mnt/workspace/trips/<short-name>/`, for example `/mnt/workspace/trips/lisbon-porto/`.
Use lowercase letters, digits and hyphens only in the name.

Write a to-do list with todo_write: one item per place, one for prices, one for the final plan.

## 3. One helper per place

For each place, start one helper with the subagent tool. Its task, in full:

> Research <place> for a <N>-day visit by <who, likes, needs>. Write `/mnt/workspace/trips/<short-name>/<place>.md`
> with: 5 to 8 things to see or do (one line each on why), 3 areas or ideas for food, how to get around, and
> rough local costs in the local currency (a coffee, a meal, a museum ticket, a day of transport). You have no
> web access: mark every opening time, price and event as "general knowledge, check before booking". Don't
> invent websites, phone numbers or bookings. Reply with one line saying the file is written.

Helpers work on their own files only. Don't let two helpers write the same file.

## 4. Prices

Read the places' files. If the local currency differs from the home currency, convert the rough daily costs
with ask_currency_helper: one request listing all the amounts, e.g. "Convert to GBP: 1.50 EUR, 30 EUR, 15 EUR".
If the helper doesn't answer, don't estimate a rate yourself: keep the local currency and say that conversion
wasn't available. Write `/mnt/workspace/trips/<short-name>/costs.md`: a table per
place with the local amount, the converted amount, and the rate and date the tool returned. Amounts are
estimates; say so once at the top.

## 5. The plan

Write `/mnt/workspace/trips/<short-name>/plan.md`:

1. One line: the trip in plain words.
2. Day by day: morning, afternoon, evening, using the places' files. Put travel between places on its own line
   with the general-knowledge label.
3. Rough total cost per person in the home currency, from `costs.md`.
4. "Check before you go": the things marked general knowledge that matter most.
5. The list of files in the folder.

## 6. Finish

Reply with a short summary (at most 8 lines) and the folder's path. Don't paste whole files into the reply.
