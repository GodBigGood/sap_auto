Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

baseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
logDir = FSO.BuildPath(baseDir, "log")
If Not FSO.FolderExists(logDir) Then
    FSO.CreateFolder logDir
End If

bootstrapLog = FSO.BuildPath(logDir, "start_silent_bootstrap.log")
cloudbaseDir = "C:\Program Files\Cloudbase Solutions\Cloudbase-Init\Python"
pythonCmd = ResolvePythonCommand("python", FSO.BuildPath(cloudbaseDir, "python.exe"))
pythonwCmd = ResolvePythonCommand("pythonw", FSO.BuildPath(cloudbaseDir, "pythonw.exe"))

If pythonCmd = "" Then
    MsgBox "Python was not found. Install Python or Cloudbase Python, then retry.", vbCritical, "SAP Operations Automation"
    WScript.Quit 9009
End If

If pythonwCmd = "" Then
    pythonwCmd = pythonCmd
End If

cmd = "cmd /c cd /d """ & baseDir & """ && " & pythonCmd & " -u install_dependencies.py > """ & bootstrapLog & """ 2>&1"
exitCode = WshShell.Run(cmd, 0, True)

If exitCode <> 0 Then
    MsgBox "Dependency installation failed. Check: " & bootstrapLog, vbCritical, "SAP Operations Automation"
    WScript.Quit exitCode
End If

cmd = "cmd /c cd /d """ & baseDir & """ && " & pythonwCmd & " launcher.py >> """ & bootstrapLog & """ 2>&1"
WshShell.Run cmd, 0, False

Function ResolvePythonCommand(commandName, fallbackPath)
    probeCommand = "cmd /c where " & commandName & " >nul 2>nul"
    If WshShell.Run(probeCommand, 0, True) = 0 Then
        ResolvePythonCommand = commandName
        Exit Function
    End If

    If FSO.FileExists(fallbackPath) Then
        ResolvePythonCommand = """" & fallbackPath & """"
    Else
        ResolvePythonCommand = ""
    End If
End Function
