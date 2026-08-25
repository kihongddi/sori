Set WshShell = CreateObject("WScript.Shell")
Set FileSystem = CreateObject("Scripting.FileSystemObject")
SoriRoot = FileSystem.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = SoriRoot
ReplaceArg = ""
If WScript.Arguments.Count > 0 Then
    If LCase(WScript.Arguments(0)) = "--replace" Then
        ReplaceArg = " --replace"
    End If
End If

Command = "py -3 -X utf8 """ & SoriRoot & "\main.py""" & ReplaceArg
WshShell.Run Command, 0, False

Set WshShell = Nothing
Set FileSystem = Nothing
