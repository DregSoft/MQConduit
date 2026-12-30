!include "nsDialogs.nsh"
!include "LogicLib.nsh"

!ifndef BUILD_UNINSTALLER
  Var LocalBrokerCheckbox
  Var LocalBrokerInstall

  !macro customPageAfterChangeDir
    Page custom LocalBrokerPageCreate LocalBrokerPageLeave
  !macroend

  !macro customInit
    StrCpy $LocalBrokerInstall "1"
  !macroend

  Function LocalBrokerPageCreate
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
      Abort
    ${EndIf}

    ${NSD_CreateLabel} 0 0 100% 34u "MQConduit can optionally install the bundled Mosquitto MQTT broker for hosting a local broker."
    Pop $0
    ${NSD_CreateCheckbox} 0 46u 100% 18u "Install Mosquitto (recommended if you want to use the local broker)"
    Pop $LocalBrokerCheckbox
    ${NSD_Check} $LocalBrokerCheckbox
    nsDialogs::Show
  FunctionEnd

  Function LocalBrokerPageLeave
    ${NSD_GetState} $LocalBrokerCheckbox $LocalBrokerInstall
  FunctionEnd
!endif

!macro customInstall
  ${If} $LocalBrokerInstall == 1
    SetOutPath "$INSTDIR\resources\mosquitto\windows"
    File /r "${PROJECT_DIR}\dist\mosquitto\windows\*.*"
  ${Else}
    RMDir /r "$INSTDIR\resources\mosquitto"
  ${EndIf}
!macroend
