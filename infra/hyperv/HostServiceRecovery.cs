using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class HostServiceRecovery
{
    [StructLayout(LayoutKind.Sequential)]
    private struct FailureActions
    {
        public uint ResetPeriod;
        public IntPtr RebootMessage, Command;
        public uint Count;
        public IntPtr Actions;
    }

    public sealed class Result
    {
        public string Service { get; set; }
        public uint[] Before { get; set; }
        public uint[] After { get; set; }
        public bool Changed { get; set; }
        public string Error { get; set; }
    }

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr OpenSCManager(string machine, string database, uint access);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr OpenService(IntPtr manager, string name, uint access);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool QueryServiceConfig2(IntPtr service, uint level, IntPtr buffer, uint size, out uint needed);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool ChangeServiceConfig2(IntPtr service, uint level, IntPtr buffer);
    [DllImport("advapi32.dll")]
    private static extern bool CloseServiceHandle(IntPtr handle);

    public static Result[] Apply(string[] names, bool checkOnly)
    {
        var results = new List<Result>();
        IntPtr manager = OpenSCManager(null, null, 1);
        if (manager == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            foreach (string name in names)
            {
                IntPtr service = OpenService(manager, name, 1), buffer = IntPtr.Zero, writable = IntPtr.Zero;
                if (service == IntPtr.Zero) continue;
                try
                {
                    uint needed;
                    QueryServiceConfig2(service, 2, IntPtr.Zero, 0, out needed);
                    if (needed == 0 || needed > 1024 * 1024) continue;
                    buffer = Marshal.AllocHGlobal((int)needed);
                    if (!QueryServiceConfig2(service, 2, buffer, needed, out needed))
                        throw new Win32Exception(Marshal.GetLastWin32Error());
                    var config = Marshal.PtrToStructure<FailureActions>(buffer);
                    if (config.Count > 1024) throw new InvalidOperationException("Unbounded service recovery actions");
                    var before = new uint[config.Count];
                    bool hasReboot = false;
                    for (int i = 0; i < before.Length; i++)
                    {
                        before[i] = (uint)Marshal.ReadInt32(config.Actions, i * 8);
                        if (before[i] == 2) hasReboot = true;
                    }
                    if (!hasReboot) continue;
                    var result = new Result { Service = name, Before = before, After = (uint[])before.Clone() };
                    results.Add(result);
                    if (checkOnly) continue;
                    // Replace only SC_ACTION_REBOOT with SC_ACTION_RESTART.
                    // Reset periods, delays, messages and other actions are preserved.
                    for (int i = 0; i < before.Length; i++)
                        if (before[i] == 2) Marshal.WriteInt32(config.Actions, i * 8, 1);
                    writable = OpenService(manager, name, 0x12); // CHANGE_CONFIG and START for a restart action
                    bool updated = false;
                    if (writable == IntPtr.Zero && name == "CoreMessagingRegistrar")
                    {
                        try
                        {
                            HostServiceAcl.ConfigureCoreMessaging(manager, handle =>
                            {
                                if (!ChangeServiceConfig2(handle, 2, buffer))
                                    throw new Win32Exception(Marshal.GetLastWin32Error());
                            });
                            updated = true;
                        }
                        catch (Exception error) { result.Error = error.Message; }
                    }
                    else if (writable != IntPtr.Zero) updated = ChangeServiceConfig2(writable, 2, buffer);
                    if (!updated)
                    {
                        if (result.Error == null) result.Error = new Win32Exception(Marshal.GetLastWin32Error()).Message;
                        continue;
                    }
                    result.Changed = true;
                    for (int i = 0; i < before.Length; i++)
                        result.After[i] = before[i] == 2 ? 1u : before[i];
                }
                finally
                {
                    if (writable != IntPtr.Zero) CloseServiceHandle(writable);
                    if (buffer != IntPtr.Zero) Marshal.FreeHGlobal(buffer);
                    CloseServiceHandle(service);
                }
            }
        }
        finally { CloseServiceHandle(manager); }
        return results.ToArray();
    }
}
