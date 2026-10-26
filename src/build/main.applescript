-- RemixVoice ランチャー
-- ダブルクリック起動と、.rhre3 / .rhref ファイルを開く操作の両方を受け取る。
--
-- このアプリは RemixVoice(サーバー)が動いているあいだ開いたままにする(stay-open)。
-- 以前は起動の合図を出したらすぐ終わっていたが、macOS は終わったアプリが起動した処理を
-- 約1秒後に止めにいく(loginwindow の quitOrKillSubordinateProcesses)。そのせいで
-- サーバーが起動の途中で黙って止められ、ブラウザの画面が開かなくなっていた。

property launcherPath : ""
property pidFile : ""
property startedAt : missing value

on run
	launchWith("")
end run

on open theFiles
	set p to ""
	repeat with f in theFiles
		set p to POSIX path of (f as alias)
		exit repeat
	end repeat
	launchWith(p)
end open

-- Dockのアイコンをもう一度クリックしたとき: 動いていれば画面を開き直す
on reopen
	launchWith("")
end reopen

on launchWith(filePath)
	set myPath to POSIX path of (path to me)
	set launcherPath to myPath & "Contents/Resources/launcher.sh"
	set pidFile to (POSIX path of (path to home folder)) & "Library/Application Support/RemixVoice/remixvoice.pid"
	set startedAt to current date
	if filePath is "" then
		do shell script quoted form of launcherPath & " >/dev/null 2>&1 &"
	else
		do shell script quoted form of launcherPath & " " & quoted form of filePath & " >/dev/null 2>&1 &"
	end if
end launchWith

-- 起動の手続き(launcher.sh)もサーバーも終わっていたら、このアプリも閉じる
on idle
	if launcherPath is "" then return 5
	-- 起動直後は、手続きが始まるまで少し待つ
	if startedAt is not missing value then
		if ((current date) - startedAt) < 10 then return 5
	end if
	set busy to do shell script "pgrep -f " & quoted form of launcherPath & " >/dev/null && echo yes || { p=$(cat " & quoted form of pidFile & " 2>/dev/null); [ -n \"$p\" ] && kill -0 \"$p\" 2>/dev/null && echo yes || echo no; }"
	if busy is "no" then quit
	return 5
end idle

-- このアプリを終了したとき: サーバーに終了を知らせる(サーバーは編集中のものを保存してから終わる)
on quit
	try
		if pidFile is not "" then
			do shell script "p=$(cat " & quoted form of pidFile & " 2>/dev/null); [ -n \"$p\" ] && kill -TERM \"$p\" 2>/dev/null; true"
		end if
	end try
	continue quit
end quit
