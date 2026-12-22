# reckon-mcp: ~21-second circuit-breaker demo.  Render from the repo root:
#   demo/make-sandbox.sh && vhs demo/demo.tape        ->  assets/demo.gif
# Install vhs: brew install vhs
Output assets/demo.gif

Require python3
Set Shell "bash"
Set FontSize 15
Set Width 1200
Set Height 880
Set Padding 24
Set Theme "Catppuccin Mocha"
Set TypingSpeed 35ms
Set WindowBar Colorful

Hide
Type "export PS1='$ ' DEMO_PAUSE=1.0 && clear" Enter
Show

Type ".venv/bin/python demo/replay.py /tmp/reckon-dogfood"
Sleep 400ms
Enter
Sleep 20s
