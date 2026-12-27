// The main program of the app: a Python that starts the launcher. Called "python", it is
// a normal Python, with which the launcher starts the demos. Unlike the program that comes
// with Python, it makes them a part of the app, with its name, icon and permissions.
#include <Python.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#ifdef __APPLE__
#include <CoreFoundation/CoreFoundation.h>
#include <mach-o/dyld.h>
#endif

static int find_program(char *path)
{
#ifdef __APPLE__
    uint32_t size = PATH_MAX;
    return _NSGetExecutablePath(path, &size) == 0;
#else // only to test this file
    return strlen(strcpy(path, getenv("LAUNCHER_PROGRAM"))) > 0;
#endif
}

static int run(int argc, char **argv, const char *executable, const char *home)
{
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    PyStatus status = PyConfig_SetBytesString(&config, &config.program_name, executable);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesString(&config, &config.executable, executable);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesString(&config, &config.base_executable, executable);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesString(&config, &config.home, home);
    if (!PyStatus_Exception(status))
        status = PyConfig_SetBytesArgv(&config, argc, argv);
    if (!PyStatus_Exception(status))
        status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status))
        Py_ExitStatusException(status);
    return Py_RunMain();
}

int main(int argc, char **argv)
{
    char program[PATH_MAX], folder[PATH_MAX], executable[PATH_MAX + 32], home[PATH_MAX + 32], log[PATH_MAX + 64] = "";
    if (!find_program(program))
        return 1;
    char *name = strrchr(program, '/');
    *name++ = 0;
    if (!realpath(program, folder)) // …/ESPARGOS Launcher.app/Contents/MacOS
        return 1;
    snprintf(executable, sizeof(executable), "%s/python", folder);
    *strrchr(folder, '/') = 0;
    snprintf(home, sizeof(home), "%s/Resources/python", folder);
    if (strcmp(name, "python") == 0)
        return run(argc, argv, executable, home);

    // Nothing from a Python environment of the user
    unsetenv("PYTHONPATH");
    unsetenv("PYTHONHOME");
    setenv("PYTHONNOUSERSITE", "1", 1);

    // Errors would be lost if the app was not started in a terminal
    if (getenv("HOME") && !isatty(STDERR_FILENO)) {
        snprintf(log, sizeof(log), "%s/Library/Logs/ESPARGOS Launcher.log", getenv("HOME"));
        if (!freopen(log, "w", stderr) || dup2(STDERR_FILENO, STDOUT_FILENO) < 0)
            log[0] = 0;
    }

    char *options[] = {executable, "-P", "-m", "pyespargos_demos.demos.launcher.main"};
    char **arguments = calloc(argc + 4, sizeof(char *));
    if (!arguments)
        return 1;
    memcpy(arguments, options, sizeof(options));
    memcpy(arguments + 4, argv + 1, (argc - 1) * sizeof(char *));
    int result = run(argc + 3, arguments, executable, home);
#ifdef __APPLE__
    if (result != 0 && log[0]) {
        CFStringRef text = CFStringCreateWithFormat(NULL, NULL, CFSTR("This file contains the details:\n%s"), log);
        CFUserNotificationDisplayAlert(0, kCFUserNotificationStopAlertLevel, NULL, NULL, NULL, CFSTR("The launcher stopped unexpectedly"), text, NULL, NULL, NULL, NULL);
    }
#endif
    return result;
}
