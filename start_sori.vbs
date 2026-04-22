Set WshShell = CreateObject("WScript.Shell")
Set WMIService = GetObject("winmgmts:\\.\root\cimv2")
Set processes = WMIService.ExecQuery("Select * from Win32_Process Where Name = 'python.exe'")

alreadyRunning = False
For Each process in processes
    If InStr(process.CommandLine, "main.py") > 0 Then
        alreadyRunning = True
        Exit For
    End If
Next

If Not alreadyRunning Then
    WshShell.Run "cmd /c cd /d C:\Users\k1203\OneDrive\Desktop\sori && py -3 -X utf8 main.py >> stdout.txt 2>> stderr.txt", 0, False
End If

Set WshShell = Nothing
