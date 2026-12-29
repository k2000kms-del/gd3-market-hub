Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set WshShell = CreateObject("WScript.Shell")
WshShell.Run """" & baseDir & "\.venv\Scripts\python.exe"" """ & baseDir & "\telegram_bot_daemon.py""", 0, False
