# Amendment 4: 6 Dec 2026. Synthesis faults fixed; what step A looks like now

## What was wrong

After 58 changes, step A ("is this change cosmetic?") had no promoted code:

- 52 attempts to write code for it had been made;
- 51 failed with an invalid response;
- the one that returned code was cut off mid-line.

There were two faults in the Adaptive Router, both now fixed in its repository:

1. **The code writer's output limit was 1,024 tokens.** The writer model reasons before
   it answers, and that used up the limit. The limit is now 16,000.
2. **Provider errors were retried on every change.** Repeated errors now back off until
   8 new agreed examples have arrived.

A trailing maths-style marker (`\boxed{x}`) after the code is also now removed.

These faults stopped step A from ever reaching the check that decides whether code is
adopted. They are corrections, not changes to the experiment. The criterion in
Amendment 1 (read on 2027-01-05) stands unchanged.

## What is known now, recorded before the read

A live attempt with the fix used one call on a copy of step A's record: 49 agreed
answers, 25 "cosmetic" and 24 not.

- The writer returned complete code.
- That code reproduced **29 of the 49** agreed answers, where answering "cosmetic"
  every time would get 25.
- The adoption check rejected it, as it should.

So the most likely result on 2027-01-05 is that step A stays with the racing models: a
judgement they agree on often enough to label, but one the writer cannot turn into
rules. If so, that is the finding, not a fault. The fixes apply from the first poll
after they reach the router's `main` branch.
