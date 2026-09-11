-- RemixVoice ランチャー
-- ダブルクリック起動と、.rhre3 / .rhref ファイルを開く操作の両方を受け取る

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

on launchWith(filePath)
	set myPath to POSIX path of (path to me)
	set launcher to myPath & "Contents/Resources/launcher.sh"
	if filePath is "" then
		do shell script quoted form of launcher & " >/dev/null 2>&1 &"
	else
		do shell script quoted form of launcher & " " & quoted form of filePath & " >/dev/null 2>&1 &"
	end if
end launchWith

