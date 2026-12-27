// Starts the launcher with the Python next to this program
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#include <windows.h>
#include <wchar.h>

#define LENGTH 32768

static wchar_t folder[LENGTH], command[LENGTH], log_file[LENGTH], message[LENGTH];

static int fail(const wchar_t *text)
{
    MessageBoxW(NULL, text, L"ESPARGOS Launcher", MB_OK | MB_ICONERROR);
    return 1;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, wchar_t *arguments, int show)
{
    (void)instance, (void)previous, (void)show;
    DWORD length = GetModuleFileNameW(NULL, folder, LENGTH);
    if (length == 0 || length == LENGTH)
        return fail(L"The folder of this program could not be found.");
    *wcsrchr(folder, L'\\') = 0;

    if (_snwprintf_s(command, LENGTH, _TRUNCATE, L"\"%s\\python\\pythonw.exe\" -P -m pyespargos_demos.demos.launcher.main %s", folder, arguments) < 0)
        return fail(L"The command line is too long.");
    // Nothing from a Python environment of the user
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");

    // Without a console, errors would be lost
    length = GetTempPathW(LENGTH - 32, log_file);
    if (length == 0 || length > LENGTH - 32)
        return fail(L"The folder for temporary files could not be found.");
    wcscat_s(log_file, LENGTH, L"espargos-launcher.log");
    SECURITY_ATTRIBUTES inherit = {sizeof(inherit), NULL, TRUE};
    HANDLE log = CreateFileW(log_file, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &inherit, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);

    STARTUPINFOW startup = {.cb = sizeof(startup)};
    if (log != INVALID_HANDLE_VALUE) {
        startup.dwFlags = STARTF_USESTDHANDLES;
        startup.hStdOutput = startup.hStdError = log;
    }
    PROCESS_INFORMATION process;
    if (!CreateProcessW(NULL, command, NULL, NULL, log != INVALID_HANDLE_VALUE, 0, NULL, NULL, &startup, &process))
        return fail(L"Python is missing. Unpack the whole ZIP file, or install the launcher again.");
    DWORD result = 1;
    WaitForSingleObject(process.hProcess, INFINITE);
    GetExitCodeProcess(process.hProcess, &result);
    if (result != 0) {
        _snwprintf_s(message, LENGTH, _TRUNCATE, L"The launcher stopped unexpectedly. This file contains the details:\n\n%s", log_file);
        return fail(message);
    }
    return 0;
}
