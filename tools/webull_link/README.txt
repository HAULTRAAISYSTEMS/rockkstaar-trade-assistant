TRADESTAAR LINK — click a stock in Tradestaar, it opens in Webull Desktop
=========================================================================

What it does
  When you send a stock from Radar, this small helper on your Mac brings
  Webull Desktop to the front, clicks Webull's own symbol search box, types
  the ticker, presses Return, and switches back to where you were.

What it never does
  It never places, changes or cancels orders and never reads your account.
  It listens only on this computer (127.0.0.1:47821) and only answers your
  Tradestaar site. It won't type anything until setup has recorded where
  Webull's search box is, so letters can't land in an order ticket or set
  off a Webull hotkey.

Install (about 2 minutes)
  1. Double-click install.command (first time: right-click → Open → Open).
  2. In System Settings → Privacy & Security → Accessibility, click +,
     press Cmd+Shift+G, paste the python3 path the installer printed, Add.
  3. On the Tradestaar setup page, click "Point at Webull's search box",
     then within 4 seconds rest the mouse on Webull's symbol search box.
  4. Click "Test with SPY". Webull should switch to SPY.

Remove
  Double-click uninstall.command.
