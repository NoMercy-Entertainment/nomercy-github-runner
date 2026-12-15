# GitHub Linux runner 9 on December 15, 2026

Times are UTC. The rolling rebuild was requested at 03:34:04 while
`github-linux-x64-9` was busy. The controller started draining at 03:56:25.
The job finished at 03:57:54. Removal with storage retained took 6 minutes
14 seconds. Registration began at 04:05:48 with 18 minutes 30 seconds left
on the operation deadline. No confirmed registration followed. At 04:24:32
the controller swept the replacement, preserved its disk and halted eight
queued replacements. Repair started at 05:10:12 and succeeded at 05:11:28.
The next job started at 05:13:02.

The worker's full I/O pressure averaged 80.60% and 79.14% over the two
intervals ending around 04:10 and 04:20. The preceding runner's image copy
took 128 seconds. Its registration started about 101 seconds before the
copy finished, close to the image's 120-second lock timeout. The same
copy during the successful repair took 35 seconds. The lost first error
prevents proving which call failed. The evidence supports a slow startup
as a possible trigger. The controller had no way to retry an unconfirmed
registration that never reached the forge.

The [recovery procedure](../runner-platform.md#51-a-runner-is-stuck-in-a-transitional-state)
now covers pressure, cold starts, phase deadlines and the single retry.
The retry consumes its allowance before dispatch. A name match, uncertain
worker, unreadable list or changed intent prevents replacement. Operators
can inspect the first redacted failure in the operation trace after closure.
An unresolved failure still stops the rolling rebuild to protect capacity.
