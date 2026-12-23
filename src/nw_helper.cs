// NightWatch (守夜人) hardware helper — Lenovo Legion WMI + EnergyDrv bridge.
// Compiled with .NET Framework csc (C# 5). Outputs a single JSON line per call.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Management;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;

namespace NwHelper
{
    internal static class Program
    {
        private const string Scope = "root\\WMI";
        private static readonly Dictionary<string, ManagementObject> Cache = new Dictionary<string, ManagementObject>();

        // Capability IDs (from Lenovo Legion Toolkit reverse engineering)
        private const uint F_SUPPORTED_MODES = 0x00070000;
        private const uint F_CPU_PL2 = 0x01010000; // ShortTermPowerLimit
        private const uint F_CPU_PL1 = 0x01020000; // LongTermPowerLimit
        private const uint F_CPU_PEAK = 0x01030000;
        private const uint F_CPU_TEMP_LIMIT = 0x01040000;
        private const uint F_CPU_CROSS = 0x01060000;
        private const uint F_CPU_TAU = 0x01070000;
        private const uint F_GPU_BOOST = 0x02010000;
        private const uint F_GPU_TGP = 0x02020000;
        private const uint F_GPU_TEMP_LIMIT = 0x02030000;
        private const uint F_GPU_TPP_OFFSET = 0x02040000;
        private const uint F_GPU_CPU_BOOST = 0x020B0000;
        private const uint F_FAN_FULL_SPEED = 0x04020000;
        private const uint F_CPU_FAN_SPEED = 0x04030001;
        private const uint F_GPU_FAN_SPEED = 0x04030002;
        private const uint F_CPU_TEMP = 0x05040000;
        private const uint F_GPU_TEMP = 0x05050000;

        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            try
            {
                if (args.Length == 0)
                {
                    Console.WriteLine("{\"ok\":false,\"error\":\"no command\"}");
                    return 2;
                }
                string cmd = args[0].ToLowerInvariant();
                switch (cmd)
                {
                    case "snapshot": Console.WriteLine(Snapshot()); return 0;
                    case "thermals": Console.WriteLine(Thermals()); return 0;
                    case "get": Console.WriteLine(GetFeatureCmd(ParseHex(args[1]))); return 0;
                    case "set": Console.WriteLine(SetFeatureCmd(ParseHex(args[1]), int.Parse(args[2], CultureInfo.InvariantCulture))); return 0;
                    case "smartfan": Console.WriteLine(SmartFanCmd(int.Parse(args[1], CultureInfo.InvariantCulture))); return 0;
                    case "gz": Console.WriteLine(GzCmd(args[1])); return 0;
                    case "fantable": Console.WriteLine(FanTableCmd()); return 0;
                    case "setfantable": Console.WriteLine(SetFanTableCmd(args)); return 0;
                    case "battread": Console.WriteLine(BattReadCmd()); return 0;
                    case "battmode": Console.WriteLine(BattModeCmd(args[1].ToLowerInvariant())); return 0;
                    case "caps": Console.WriteLine(CapsCmd()); return 0;
                    case "diag": Console.WriteLine(DiagCmd()); return 0;
                    default: Console.WriteLine("{\"ok\":false,\"error\":\"unknown command\"}"); return 2;
                }
            }
            catch (Exception ex)
            {
                Exception inner = ex;
                while (inner.InnerException != null) inner = inner.InnerException;
                Console.WriteLine("{\"ok\":false,\"error\":" + J(inner.Message) + "}");
                return 1;
            }
        }

        // ---------------------------------------------------------------- WMI plumbing

        private static ManagementObject Instance(string cls)
        {
            ManagementObject cached;
            if (Cache.TryGetValue(cls, out cached)) return cached;
            ManagementObjectSearcher s = new ManagementObjectSearcher(Scope, "SELECT * FROM " + cls);
            foreach (ManagementObject o in s.Get())
            {
                Cache[cls] = o;
                return o;
            }
            throw new InvalidOperationException("no instance of " + cls);
        }

        private static ManagementBaseObject Call(string cls, string method, Dictionary<string, object> args)
        {
            ManagementObject mo = Instance(cls);
            ManagementBaseObject inParams = mo.GetMethodParameters(method);
            if (args != null)
                foreach (KeyValuePair<string, object> kv in args)
                    inParams[kv.Key] = kv.Value;
            return mo.InvokeMethod(method, inParams, null);
        }

        private static int GetFeature(uint id)
        {
            Dictionary<string, object> a = new Dictionary<string, object>();
            a["IDs"] = (uint)id;
            ManagementBaseObject res = Call("LENOVO_OTHER_METHOD", "GetFeatureValue", a);
            if (res == null) throw new InvalidOperationException("GetFeatureValue returned null");
            return Convert.ToInt32(res.Properties["Value"].Value, CultureInfo.InvariantCulture);
        }

        private static void SetFeature(uint id, int value)
        {
            Dictionary<string, object> a = new Dictionary<string, object>();
            a["IDs"] = (uint)id;
            a["value"] = (uint)value;
            Call("LENOVO_OTHER_METHOD", "SetFeatureValue", a);
        }

        private static int Gz(string method)
        {
            ManagementBaseObject res = Call("LENOVO_GAMEZONE_DATA", method, new Dictionary<string, object>());
            if (res == null) throw new InvalidOperationException("GZ method returned null: " + method);
            return Convert.ToInt32(res.Properties["Data"].Value, CultureInfo.InvariantCulture);
        }

        private static string TryGz(string method, out bool ok)
        {
            try { ok = true; return Gz(method).ToString(CultureInfo.InvariantCulture); }
            catch { ok = false; return "null"; }
        }

        // ---------------------------------------------------------------- commands

        private static string Snapshot()
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("{");
            sb.Append("\"ok\":true");
            sb.Append(",\"isAdmin\":" + (IsAdmin() ? "true" : "false"));
            bool ok1;
            sb.Append(",\"smartFanMode\":" + TryGz("GetSmartFanMode", out ok1));
            sb.Append(",\"thermalMode\":" + TryGz("GetThermalMode", out ok1));
            sb.Append(",\"chargeMode\":" + TryGz("GetPowerChargeMode", out ok1));
            sb.Append(",\"legionZoneRunning\":" + (IsProcessRunning("LegionZone") || IsProcessRunning("LZTray") ? "true" : "false"));
            sb.Append(",\"cpuTemp\":" + TryFeature(F_CPU_TEMP));
            sb.Append(",\"gpuTemp\":" + TryFeature(F_GPU_TEMP));
            sb.Append(",\"cpuFan\":" + TryFeature(F_CPU_FAN_SPEED));
            sb.Append(",\"gpuFan\":" + TryFeature(F_GPU_FAN_SPEED));
            sb.Append(",\"cpuPl1\":" + TryFeature(F_CPU_PL1));
            sb.Append(",\"cpuPl2\":" + TryFeature(F_CPU_PL2));
            sb.Append(",\"cpuPeak\":" + TryFeature(F_CPU_PEAK));
            sb.Append(",\"cpuTempLimit\":" + TryFeature(F_CPU_TEMP_LIMIT));
            sb.Append(",\"cpuCross\":" + TryFeature(F_CPU_CROSS));
            sb.Append(",\"cpuTau\":" + TryFeature(F_CPU_TAU));
            sb.Append(",\"gpuBoost\":" + TryFeature(F_GPU_BOOST));
            sb.Append(",\"gpuTgp\":" + TryFeature(F_GPU_TGP));
            sb.Append(",\"gpuTempLimit\":" + TryFeature(F_GPU_TEMP_LIMIT));
            sb.Append(",\"gpuTppOffset\":" + TryFeature(F_GPU_TPP_OFFSET));
            sb.Append(",\"gpuCpuBoost\":" + TryFeature(F_GPU_CPU_BOOST));
            sb.Append(",\"fanFullSpeed\":" + TryFeature(F_FAN_FULL_SPEED));
            sb.Append(",\"supportedModes\":" + TryFeature(F_SUPPORTED_MODES));
            sb.Append(",\"cpuFanMax\":" + FanMax(4, 1));
            sb.Append(",\"gpuFanMax\":" + FanMax(5, 2));
            sb.Append("}");
            return sb.ToString();
        }
        private static string Thermals()
        {
            // 轻量温控快照：只读 4 项（CPU/GPU 温度 + 风扇转速），给调速闭环与面板实时刷新用。
            // 全量 Snapshot() 要串行调 ~20 路 WMI，满载时会超过 20s 超时；这里 4 路通常几百毫秒内返回。
            StringBuilder sb = new StringBuilder();
            sb.Append("{");
            sb.Append("\"ok\":true");
            sb.Append(",\"cpuTemp\":" + TryFeature(F_CPU_TEMP));
            sb.Append(",\"gpuTemp\":" + TryFeature(F_GPU_TEMP));
            sb.Append(",\"cpuFan\":" + TryFeature(F_CPU_FAN_SPEED));
            sb.Append(",\"gpuFan\":" + TryFeature(F_GPU_FAN_SPEED));
            sb.Append("}");
            return sb.ToString();
        }

        private static string TryFeature(uint id)
        {
            try { return GetFeature(id).ToString(CultureInfo.InvariantCulture); }
            catch { return "null"; }
        }

        private static string FanMax(int sensorId, int fanId)
        {
            try
            {
                ManagementObjectSearcher s = new ManagementObjectSearcher(Scope,
                    string.Format("SELECT * FROM LENOVO_FAN_TABLE_DATA WHERE Sensor_ID = {0} AND Fan_Id = {1}", sensorId, fanId));
                int max = 0;
                foreach (ManagementObject o in s.Get())
                {
                    int v = Convert.ToInt32(o["CurrentFanMaxSpeed"]);
                    if (v > max) max = v;
                }
                return max.ToString(CultureInfo.InvariantCulture);
            }
            catch { return "null"; }
        }

        private static string GetFeatureCmd(uint id)
        {
            return "{\"ok\":true,\"id\":" + J("0x" + id.ToString("X8")) + ",\"value\":" + GetFeature(id) + "}";
        }

        private static string SetFeatureCmd(uint id, int val)
        {
            SetFeature(id, val);
            int check = GetFeature(id);
            return "{\"ok\":true,\"id\":" + J("0x" + id.ToString("X8")) + ",\"value\":" + check + "}";
        }

        private static string SmartFanCmd(int mode)
        {
            Dictionary<string, object> a = new Dictionary<string, object>();
            a["Data"] = (uint)mode;
            Call("LENOVO_GAMEZONE_DATA", "SetSmartFanMode", a);
            System.Threading.Thread.Sleep(150);
            int check = Gz("GetSmartFanMode");
            return "{\"ok\":true,\"requested\":" + mode + ",\"smartFanMode\":" + check + "}";
        }

        private static string GzCmd(string method)
        {
            int v = Gz(method);
            return "{\"ok\":true,\"method\":" + J(method) + ",\"data\":" + v + "}";
        }

        private static string FanTableCmd()
        {
            ManagementObjectSearcher s = new ManagementObjectSearcher(Scope, "SELECT * FROM LENOVO_FAN_TABLE_DATA");
            StringBuilder sb = new StringBuilder();
            sb.Append("{\"ok\":true,\"tables\":[");
            bool first = true;
            foreach (ManagementObject o in s.Get())
            {
                if (!first) sb.Append(",");
                first = false;
                sb.Append("{\"mode\":" + Convert.ToInt32(o["Mode"]) +
                          ",\"fan\":" + Convert.ToInt32(o["Fan_Id"]) +
                          ",\"sensor\":" + Convert.ToInt32(o["Sensor_ID"]) +
                          ",\"curMax\":" + Convert.ToInt32(o["CurrentFanMaxSpeed"]) +
                          ",\"speeds\":[" + JoinArray(o["FanTable_Data"]) + "]" +
                          ",\"temps\":[" + JoinArray(o["SensorTable_Data"]) + "]}");
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static string JoinArray(object arr)
        {
            ushort[] u = arr as ushort[];
            if (u != null)
            {
                string[] parts = new string[u.Length];
                for (int i = 0; i < u.Length; i++) parts[i] = u[i].ToString(CultureInfo.InvariantCulture);
                return string.Join(",", parts);
            }
            int[] ii = arr as int[];
            if (ii != null)
            {
                string[] parts2 = new string[ii.Length];
                for (int i = 0; i < ii.Length; i++) parts2[i] = ii[i].ToString(CultureInfo.InvariantCulture);
                return string.Join(",", parts2);
            }
            return "";
        }

        private static string SetFanTableCmd(string[] args)
        {
            if (args.Length != 11) throw new ArgumentException("setfantable needs 10 levels (0..10)");
            byte[] table = new byte[64];
            table[0] = 1; // FSTM
            table[1] = 0; // FSID
            // FSTL = 0 (bytes 2..5)
            for (int i = 0; i < 10; i++)
            {
                ushort lv = ushort.Parse(args[i + 1], CultureInfo.InvariantCulture);
                if (lv > 10) throw new ArgumentException("fan level must be 0..10");
                byte[] b = BitConverter.GetBytes(lv);
                table[6 + i * 2] = b[0];
                table[6 + i * 2 + 1] = b[1];
            }
            Dictionary<string, object> a = new Dictionary<string, object>();
            a["FanTable"] = table;
            ManagementBaseObject res = Call("LENOVO_FAN_METHOD", "Fan_Set_Table", a);
            string extra = "";
            if (res != null)
            {
                foreach (PropertyData p in res.Properties)
                {
                    if (p.Name == "ReturnValue") continue;
                    if (p.Value != null) extra += ",\"" + p.Name + "\":" + J(Convert.ToString(p.Value, CultureInfo.InvariantCulture));
                }
            }
            return "{\"ok\":true,\"applied\":[" + string.Join(",", SubArray(args, 1)) + "]" + extra + "}";
        }

        private static string[] SubArray(string[] a, int start)
        {
            string[] r = new string[a.Length - start];
            for (int i = start; i < a.Length; i++) r[i - start] = a[i];
            return r;
        }

        private static string CapsCmd()
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("{\"ok\":true,\"cap0\":[");
            bool first = true;
            foreach (ManagementObject o in new ManagementObjectSearcher(Scope, "SELECT * FROM LENOVO_CAPABILITY_DATA_00").Get())
            {
                if (!first) sb.Append(",");
                first = false;
                sb.Append("{\"id\":" + Convert.ToInt64(o["IDs"]) + ",\"cap\":" + Convert.ToInt32(o["Capability"]) + ",\"def\":" + Convert.ToInt32(o["DefaultValue"]) + "}");
            }
            sb.Append("],\"cap1\":[");
            first = true;
            foreach (ManagementObject o in new ManagementObjectSearcher(Scope, "SELECT * FROM LENOVO_CAPABILITY_DATA_01").Get())
            {
                if (!first) sb.Append(",");
                first = false;
                sb.Append("{\"id\":" + Convert.ToInt64(o["IDs"]) + ",\"cap\":" + Convert.ToInt32(o["Capability"]) +
                          ",\"def\":" + Convert.ToInt32(o["DefaultValue"]) + ",\"min\":" + Convert.ToInt32(o["MinValue"]) +
                          ",\"max\":" + Convert.ToInt32(o["MaxValue"]) + ",\"step\":" + Convert.ToInt32(o["Step"]) + "}");
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static string DiagCmd()
        {
            return "{\"ok\":true,\"isAdmin\":" + (IsAdmin() ? "true" : "false") + "}";
        }

        // ---------------------------------------------------------------- EnergyDrv battery charge mode

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sec, uint disp, uint flags, IntPtr templ);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool DeviceIoControl(IntPtr h, uint code, ref uint inBuf, uint inSize, out uint outBuf, uint outSize, out uint returned, IntPtr overlapped);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr h);

        private const uint IOCTL_ENERGY_BATTERY_CHARGE_MODE = 0x831020F8;

        private static uint RawSendChargeMode(uint inCode)
        {
            IntPtr h = CreateFileW("\\\\.\\EnergyDrv", 0xC0000000, 3, IntPtr.Zero, 3, 0x80, IntPtr.Zero);
            if (h == new IntPtr(-1)) throw new InvalidOperationException("EnergyDrv open failed, err=" + Marshal.GetLastWin32Error());
            try
            {
                uint outBuf;
                uint ret;
                uint inCopy = inCode;
                bool ok = DeviceIoControl(h, IOCTL_ENERGY_BATTERY_CHARGE_MODE, ref inCopy, 4, out outBuf, 4, out ret, IntPtr.Zero);
                if (!ok) throw new InvalidOperationException("DeviceIoControl failed, err=" + Marshal.GetLastWin32Error());
                return outBuf;
            }
            finally { CloseHandle(h); }
        }

        private static uint ReverseBytes(uint v)
        {
            return ((v & 0x000000FF) << 24) | ((v & 0x0000FF00) << 8) | ((v & 0x00FF0000) >> 8) | ((v & 0xFF000000) >> 24);
        }

        // returns 0=normal charging, 1=rapid charge, 2=conservation, -1=unknown
        private static int DecodeChargeState(uint raw)
        {
            uint s = ReverseBytes(raw);
            bool bit17 = (s & (1u << 17)) != 0;
            bool bit26 = (s & (1u << 26)) != 0;
            bool bit29 = (s & (1u << 29)) != 0;
            if (bit17) return bit26 ? 1 : 0;
            if (bit29) return 2;
            return -1;
        }

        private static string StateName(int s)
        {
            if (s == 0) return "normal";
            if (s == 1) return "rapid";
            if (s == 2) return "conservation";
            return "unknown";
        }

        private static string BattReadCmd()
        {
            uint raw = RawSendChargeMode(0xFF);
            int st = DecodeChargeState(raw);
            return "{\"ok\":true,\"raw\":" + J("0x" + raw.ToString("X8")) + ",\"state\":" + J(StateName(st)) + ",\"code\":" + st + "}";
        }

        private static string BattModeCmd(string want)
        {
            uint raw = RawSendChargeMode(0xFF);
            int last = DecodeChargeState(raw);
            uint[] codes;
            if (want == "conservation")
                codes = (last == 1) ? new uint[] { 0x8, 0x3 } : new uint[] { 0x3 };
            else if (want == "normal")
                codes = (last == 2) ? new uint[] { 0x5 } : new uint[] { 0x8 };
            else if (want == "rapid")
                codes = (last == 2) ? new uint[] { 0x5, 0x7 } : new uint[] { 0x7 };
            else throw new ArgumentException("battmode expects normal|conservation|rapid");

            foreach (uint c in codes) RawSendChargeMode(c);
            uint after = 0;
            int st = -1;
            for (int i = 0; i < 10; i++)
            {
                System.Threading.Thread.Sleep(80);
                after = RawSendChargeMode(0xFF);
                st = DecodeChargeState(after);
                if (StateName(st) == want) break;
            }
            return "{\"ok\":true,\"requested\":" + J(want) + ",\"state\":" + J(StateName(st)) + ",\"raw\":" + J("0x" + after.ToString("X8")) + ",\"verified\":" + (StateName(st) == want ? "true" : "false") + "}";
        }

        // ---------------------------------------------------------------- misc

        private static bool IsAdmin()
        {
            try
            {
                WindowsIdentity id = WindowsIdentity.GetCurrent();
                WindowsPrincipal p = new WindowsPrincipal(id);
                return p.IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch { return false; }
        }

        private static bool IsProcessRunning(string name)
        {
            try
            {
                System.Diagnostics.Process[] ps = System.Diagnostics.Process.GetProcessesByName(name);
                return ps != null && ps.Length > 0;
            }
            catch { return false; }
        }

        private static uint ParseHex(string s)
        {
            if (s.StartsWith("0x", StringComparison.OrdinalIgnoreCase)) s = s.Substring(2);
            return uint.Parse(s, NumberStyles.HexNumber, CultureInfo.InvariantCulture);
        }

        private static string J(string s)
        {
            if (s == null) return "null";
            StringBuilder sb = new StringBuilder("\"");
            foreach (char c in s)
            {
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.Append("\\u" + ((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append("\"");
            return sb.ToString();
        }
    }
}