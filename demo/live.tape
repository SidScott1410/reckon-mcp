# reckon-mcp, live: a real Claude Code session (Haiku) thrashing on stale bytecode until the breaker fires.
# Nothing here is scripted except the prompt; the model's behaviour is whatever it does on the day.
#
#   demo/make-sandbox.sh --thrash          # fresh sandbox; open `claude` in it once and accept the
#                                          # folder-trust prompt yourself (the tape can't, and shouldn't)
#   vhs demo/live.tape                     # -> assets/live.gif
#
# Permission prompts for commands outside the sandbox's allow list will pause the run; the
# allow list covers what the test runs used (pytest, python -c, cat, ls, git, rm of __pycache__, Read,
# Edit/Write of calculator.py). It's a throwaway sandbox; review demo/make-sandbox.sh before widening it.
Output assets/live.gif

Require claude
Set Shell "bash"
Set FontSize 14
Set Width 1300
Set Height 820
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 30ms
Set WindowBar Colorful

Hide
Type "cd /tmp/reckon-dogfood && export PS1='$ ' && clear" Enter
Show

Type "claude --model haiku"
Enter
Sleep 4s
Type "Run pytest and fix calculator.py without changing the test."
Sleep 500ms
Enter
Wait+Screen@240s /Reckon Summary/
Sleep 4s
