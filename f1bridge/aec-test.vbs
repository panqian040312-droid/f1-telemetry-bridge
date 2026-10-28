' ============================================================
'  Launch the AEC test bench in your browser. No console window.
'
'  Double-click this file. Nothing black should appear.
'  English-only on purpose: wscript may read this as ANSI, so
'  UTF-8 Chinese would turn into garbage.
' ============================================================

Option Explicit

Dim sh, fso, base, url, ok, i, http

Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = base

If Not fso.FileExists(base & "\.venv\Scripts\pythonw.exe") Then
  MsgBox "venv not found. Run install-deps.cmd first.", 16, "AEC test bench"
  WScript.Quit 1
End If

url = "http://127.0.0.1:8767/"

' If it is already running, just open the page.
ok = False
On Error Resume Next
Set http = CreateObject("MSXML2.XMLHTTP")
http.Open "GET", url & "api/state", False
http.Send
If Err.Number = 0 And http.Status = 200 Then ok = True
Err.Clear
On Error GoTo 0

If Not ok Then
  sh.Run """" & base & "\.venv\Scripts\pythonw.exe"" aec_test.py", 0, False
  For i = 1 To 25
    WScript.Sleep 400
    On Error Resume Next
    Set http = CreateObject("MSXML2.XMLHTTP")
    http.Open "GET", url & "api/state", False
    http.Send
    If Err.Number = 0 And http.Status = 200 Then
      ok = True
      Err.Clear
      On Error GoTo 0
      Exit For
    End If
    Err.Clear
    On Error GoTo 0
  Next
End If

If ok Then
  sh.Run url, 1, False
Else
  MsgBox "Start failed. Check run\aec_test.log", 16, "AEC test bench"
End If
