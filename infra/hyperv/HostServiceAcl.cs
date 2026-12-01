using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

// A narrowly scoped service-configuration operation. Restore the original
// owner and DACL before closing the authorized handles; never restart a service.
public static class HostServiceAcl
{
    [StructLayout(LayoutKind.Sequential)] private struct Luid { public uint Low; public int High; }
    [StructLayout(LayoutKind.Sequential)] private struct Privilege { public uint Count; public Luid Id; public uint Attributes; }
    [DllImport("kernel32.dll")] private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr value);
    [DllImport("advapi32.dll", SetLastError=true)] private static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern bool LookupPrivilegeValue(string system, string name, out Luid id);
    [DllImport("advapi32.dll", SetLastError=true)] private static extern bool AdjustTokenPrivileges(IntPtr token, bool disable, ref Privilege value, uint size, IntPtr previous, IntPtr returned);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern IntPtr OpenService(IntPtr manager, string name, uint access);
    [DllImport("advapi32.dll")] private static extern bool CloseServiceHandle(IntPtr handle);
    [DllImport("advapi32.dll", SetLastError=true)] private static extern bool QueryServiceObjectSecurity(IntPtr service, uint information, IntPtr descriptor, uint size, out uint needed);
    [DllImport("advapi32.dll", SetLastError=true)] private static extern bool SetServiceObjectSecurity(IntPtr service, uint information, IntPtr descriptor);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string text, uint revision, out IntPtr descriptor, out uint size);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern bool ConvertSecurityDescriptorToStringSecurityDescriptor(IntPtr descriptor, uint revision, uint information, out IntPtr text, out uint length);

    private static void Require(bool success)
    {
        if (!success) throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    private static void Enable(string name)
    {
        IntPtr token;
        Require(OpenProcessToken(GetCurrentProcess(), 0x28, out token));
        try
        {
            Luid id;
            Require(LookupPrivilegeValue(null, name, out id));
            var privilege = new Privilege { Count=1, Id=id, Attributes=2 };
            Require(AdjustTokenPrivileges(token, false, ref privilege, 0, IntPtr.Zero, IntPtr.Zero));
            if (Marshal.GetLastWin32Error() == 1300) throw new InvalidOperationException(name + " is unavailable");
        }
        finally { CloseHandle(token); }
    }

    public static void ConfigureCoreMessaging(IntPtr manager, Action<IntPtr> configure)
    {
        const string name = "CoreMessagingRegistrar";
        Enable("SeTakeOwnershipPrivilege");
        Enable("SeRestorePrivilege");
        IntPtr read = IntPtr.Zero, owner = IntPtr.Zero, dacl = IntPtr.Zero, writable = IntPtr.Zero;
        IntPtr original = IntPtr.Zero, systemOwner = IntPtr.Zero, patched = IntPtr.Zero, text = IntPtr.Zero;
        bool ownerChanged = false, daclChanged = false;
        try
        {
            read = OpenService(manager, name, 0x20000);
            if (read == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            uint size;
            QueryServiceObjectSecurity(read, 5, IntPtr.Zero, 0, out size);
            if (size == 0 || size > 65536) throw new InvalidOperationException("Invalid service security descriptor");
            original = Marshal.AllocHGlobal((int)size);
            Require(QueryServiceObjectSecurity(read, 5, original, size, out size));
            Require(ConvertSecurityDescriptorToStringSecurityDescriptor(original, 1, 5, out text, out size));
            string sddl = Marshal.PtrToStringUni(text);
            const string backup = @"C:\ProgramData\NoMercy\HostRestartPolicy\CoreMessagingRegistrar.security.before.sddl";
            if (!System.IO.File.Exists(backup)) System.IO.File.WriteAllText(backup, sddl);
            int firstAce = sddl.IndexOf('(', sddl.IndexOf("D:", StringComparison.Ordinal));
            if (firstAce < 0) throw new InvalidOperationException("Expected an explicit service DACL");
            Require(ConvertStringSecurityDescriptorToSecurityDescriptor("O:SY", 1, out systemOwner, out size));
            Require(ConvertStringSecurityDescriptorToSecurityDescriptor(sddl.Insert(firstAce, "(A;;DCRP;;;SY)"), 1, out patched, out size));
            owner = OpenService(manager, name, 0x80000);
            if (owner == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            Require(SetServiceObjectSecurity(owner, 1, systemOwner));
            ownerChanged = true;
            dacl = OpenService(manager, name, 0x40000);
            if (dacl == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            Require(SetServiceObjectSecurity(dacl, 4, patched));
            daclChanged = true;
            writable = OpenService(manager, name, 0x12);
            if (writable == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
            configure(writable);
        }
        finally
        {
            try
            {
                try { if (daclChanged) Require(SetServiceObjectSecurity(dacl, 4, original)); }
                finally { if (ownerChanged) Require(SetServiceObjectSecurity(owner, 1, original)); }
            }
            finally
            {
                foreach (IntPtr handle in new[] { writable, dacl, owner, read })
                    if (handle != IntPtr.Zero) CloseServiceHandle(handle);
                foreach (IntPtr memory in new[] { systemOwner, patched, text })
                    if (memory != IntPtr.Zero) LocalFree(memory);
                if (original != IntPtr.Zero) Marshal.FreeHGlobal(original);
            }
        }
    }
}
