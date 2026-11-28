' Dopo un riavvio riprende senza finestre l'elaborazione completa (attività pianificata "StudyHub riprendi", all'accesso).
' Riparte solo se l'ultimo giro non è finito ("finished_at": null in ~/.studyhub/full_run.json): un giro concluso non
' viene rifatto. Due copie insieme non sono un problema: il lock di elabora-tutto fa uscire subito la seconda.
' Log in %TEMP%\studyhub-fullrun.log.
Set sh = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
stato = sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\.studyhub\full_run.json"
If Not fs.FileExists(stato) Then WScript.Quit 0
Set f = fs.OpenTextFile(stato, 1)
testo = f.ReadAll
f.Close
Set re = New RegExp
re.Pattern = """finished_at""\s*:\s*null"
If Not re.Test(testo) Then WScript.Quit 0
dir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
logf = sh.ExpandEnvironmentStrings("%TEMP%") & "\studyhub-fullrun.log"
sh.Run "cmd /c """"" & dir & "studyhub.bat"" elabora-tutto >> """ & logf & """ 2>&1""", 0, False
