# Bots

## Mirror Lake Duo Farm

`Mirror Lake Duo Farm.txt` is an expert-mode, exactly-two-client route:

- p1 is the Balance support wizard and always enters each fight first.
- p2 is the Storm hitter and joins only after p1 combat is confirmed.
- The bot loads the built-in `Mirror Lake Duo Farm` combat profile automatically.
- Leave the global Combat toggle off; the route runs its own role-specific combat handlers.
- Start both clients in Baobab Crossroads with p1/p2 assigned correctly.
- Storm uses Tempest/Storm Lord lethal checks and discards unused prism cards in fights 2/3.
- After each fight, bounded local health-wisp recovery runs before the route advances.
- If local healing fails, the optional Savannah fallback returns through `ResumeInstanceButton` without using `END`.

The route uses bounded sigil, zone-transition, and combat-entry retries. Auto Dialogue can remain enabled for naturally occurring dungeon dialogue.
