' ============================================================
'  Launch the broadcast audit. Generates "播报审计.html" and opens it.
'
'  Double-click this file. Nothing black should appear.
'  English-only on purpose: wscript may read this as ANSI,
'  so no Chinese literals in here (the report name is built by Python).
' ============================================================

Option Explicit

Dim sh, fso, base, py, rc

Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = base

py = base & "\.venv\Scripts\python.exe"
If Not fso.FileExists(py) Then
  py = "python.exe"
End If

If Not fso.FileExists(base & "\broadcast_audit.py") Then
  MsgBox "broadcast_audit.py not found next to this file.", 16, "Broadcast audit"
  WScript.Quit 1
End If

' Window style 0 = hidden. Wait = True so a double-click can't stack up
' several runs fighting over the same report file.
rc = sh.Run("""" & py & """ """ & base & "\broadcast_audit.py""", 0, True)

If rc <> 0 Then
  MsgBox "Audit exited with code " & rc & "." & vbCrLf & vbCrLf & _
         "Open broadcast_audit.py in VSCode and run it there -" & vbCrLf & _
         "the error will show up in the panel below.", 16, "Broadcast audit"
End If
