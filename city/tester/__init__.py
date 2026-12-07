"""The tester: plain scripts that break and probe the city on a schedule.

health (every 15 minutes), website (every 6 hours), passive (ZAP baseline of
the live site, daily), attack (a throwaway copy of the stack, weekly), drills
(one fault at a time, weekly), restore (last night's dump in a throwaway
database, weekly), review (the city's code, weekly). Each run is a test_runs
row; what it finds is a findings row, open until a later run no longer finds it.
"""
