Set WshShell = CreateObject("WScript.Shell")
Set FileSystem = CreateObject("Scripting.FileSystemObject")
SoriRoot = FileSystem.GetParentFolderName(WScript.ScriptFullName)
ReplaceArg = ""
If WScript.Arguments.Count > 0 Then
    If LCase(WScript.Arguments(0)) = "--replace" Then
        ReplaceArg = " --replace"
    End If
End If

Command = "cmd /c cd /d """ & SoriRoot & """ && py -3 -X utf8 """ _
    & SoriRoot & "\main.py""" & ReplaceArg _
    & " >> """ & SoriRoot & "\stdout.txt"" 2>> """ & SoriRoot & "\stderr.txt"""
WshShell.Run Command, 0, False

Set WshShell = Nothing
Set FileSystem = Nothing
