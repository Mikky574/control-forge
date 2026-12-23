@echo off
cd /d "%~dp0"
set "fx=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319"
"%fx%\csc.exe" /nologo /codepage:65001 /target:exe /out:Observer.exe /r:"%fx%\WPF\UIAutomationClient.dll" /r:"%fx%\WPF\UIAutomationTypes.dll" /r:"%fx%\WPF\WindowsBase.dll" /r:System.Web.Extensions.dll Observer.cs
