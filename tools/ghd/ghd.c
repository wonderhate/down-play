#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#define COMMAND_LINE_MAX 32768

static const char UNAVAILABLE[] =
    "{\"error\": {\"code\": \"instanceUnavailable\", \"message\": \"Cannot start DownPlay.exe next to the bin folder.\"}}\n";

static const wchar_t *skipProgram(const wchar_t *commandLine) {
    if (*commandLine == L'"') {
        commandLine = wcschr(commandLine + 1, L'"');
        commandLine = commandLine ? commandLine + 1 : L"";
    } else {
        while (*commandLine && *commandLine != L' ' && *commandLine != L'\t') commandLine++;
    }
    while (*commandLine == L' ' || *commandLine == L'\t') commandLine++;
    return commandLine;
}

static void copyOutput(HANDLE reader, HANDLE output) {
    char buffer[8192];
    DWORD count;
    while (ReadFile(reader, buffer, sizeof(buffer), &count, NULL) && count) {
        for (DWORD offset = 0; offset < count;) {
            DWORD written;
            if (!WriteFile(output, buffer + offset, count - offset, &written, NULL) || !written) return;
            offset += written;
        }
    }
}

int wmain(void) {
    wchar_t program[MAX_PATH];
    DWORD length = GetModuleFileNameW(NULL, program, MAX_PATH);
    if (length == 0 || length == MAX_PATH) return 1;
    for (int i = 0; i < 2; i++) *wcsrchr(program, L'\\') = L'\0';
    wcscat_s(program, MAX_PATH, L"\\DownPlay.exe");

    static wchar_t commandLine[COMMAND_LINE_MAX];
    if (_snwprintf_s(commandLine, COMMAND_LINE_MAX, _TRUNCATE, L"\"%ls\" ghd %ls", program,
                     skipProgram(GetCommandLineW())) < 0) return 2;

    HANDLE output = GetStdHandle(STD_OUTPUT_HANDLE);
    SECURITY_ATTRIBUTES inheritable = {sizeof(inheritable), NULL, TRUE};
    HANDLE reader = NULL;
    HANDLE writer = NULL;
    HANDLE nullDevice = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE,
                                    FILE_SHARE_READ | FILE_SHARE_WRITE, &inheritable,
                                    OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    PROCESS_INFORMATION process;
    BOOL started = FALSE;
    if (nullDevice != INVALID_HANDLE_VALUE &&
        CreatePipe(&reader, &writer, &inheritable, 0) &&
        SetHandleInformation(reader, HANDLE_FLAG_INHERIT, 0)) {
        STARTUPINFOW startup = {sizeof(startup)};
        startup.dwFlags = STARTF_USESTDHANDLES;
        startup.hStdInput = nullDevice;
        startup.hStdOutput = writer;
        startup.hStdError = nullDevice;
        started = CreateProcessW(program, commandLine, NULL, NULL, TRUE, 0, NULL, NULL, &startup, &process);
    }
    if (writer) CloseHandle(writer);
    if (nullDevice != INVALID_HANDLE_VALUE) CloseHandle(nullDevice);

    DWORD exitCode = 1;
    if (started) {
        CloseHandle(process.hThread);
        copyOutput(reader, output);
        CloseHandle(reader);
        WaitForSingleObject(process.hProcess, INFINITE);
        GetExitCodeProcess(process.hProcess, &exitCode);
        CloseHandle(process.hProcess);
    } else {
        if (reader) CloseHandle(reader);
        DWORD written;
        WriteFile(output, UNAVAILABLE, sizeof(UNAVAILABLE) - 1, &written, NULL);
    }
    return (int)exitCode;
}
