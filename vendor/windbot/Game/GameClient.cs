using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Threading;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;
using WindBot.Game.Remote;
using YGOSharp.Network;
using YGOSharp.Network.Enums;
using YGOSharp.Network.Utils;

namespace WindBot.Game
{
    public class GameClient
    {
        private static long _nextInstanceId;

        public YGOClient Connection { get; private set; }
        public long InstanceId { get; private set; }
        public string ExecutorName { get; private set; }
        public string CurrentSTOCMessage { get; private set; }
        public string Username;
        public string Deck;
        public string DeckFile;
        public string Dialog;
        public int Hand;
        public bool Debug;
        public bool _chat;
        public bool AutoReady { get; private set; }
        public bool RoomOnly { get; private set; }
        public ManagedRoomStatus ManagedStatus { get; private set; }
        public HostTelemetry Telemetry { get; private set; }
        private string _serverHost;
        private int _serverPort;
        private short _proVersion;

        private string _roomInfo;

        private GameBehavior _behavior;
        private string _controlDir;

        public GameClient(WindBotInfo Info)
        {
            InstanceId = Interlocked.Increment(ref _nextInstanceId);
            Username = Info.Name;
            Deck = Info.Deck;
            DeckFile = Info.DeckFile;
            Dialog = Info.Dialog;
            Hand = Info.Hand;
            Debug = Info.Debug;
            _chat = Info.Chat;
            _serverHost = Info.Host;
            _serverPort = Info.Port;
            _roomInfo = Info.HostInfo;
            _proVersion = (short)Info.Version;
            AutoReady = Config.GetBool("AutoReady", true);
            RoomOnly = Config.GetBool("RoomOnly", false);
            ManagedStatus = new ManagedRoomStatus(Config.GetString("ManagedStatusFile"));
            Telemetry = new HostTelemetry(RoomOnly ? null : Config.GetString("HostDir"), RedactRoomPassword);
            _controlDir = Config.GetString("ManagedControlDir");
            if (RemoteBridge.Strict)
                RemoteBridge.OnDecision = delegate(string phase, int seq) { ManagedStatus.Report(phase, "decision_id", seq); };
        }

        internal void SetDeckContext(string executorName)
        {
            ExecutorName = executorName;
        }

        internal void SetCurrentSTOCMessage(string message)
        {
            CurrentSTOCMessage = message;
            ManagedStatus.Report(null, "last_packet", message);
        }

        public string GetLogContext()
        {
            return "Instance=" + InstanceId
                + ", Bot=" + (Username ?? "<null>")
                + ", Executor=" + (ExecutorName ?? "<not initialized>")
                + ", STOCMessage=" + (CurrentSTOCMessage ?? "<none>");
        }

        public void Start()
        {
            Connection = new YGOClient();
            _behavior = new GameBehavior(this);

            Connection.Connected += OnConnected;
            Connection.Disconnected += OnDisconnected;
            Connection.PacketReceived += OnPacketReceived;

            IPAddress target_address;
            try
            {
                target_address = IPAddress.Parse(_serverHost);
            }
            catch (System.Exception)
            {
                IPHostEntry _hostEntry = Dns.GetHostEntry(_serverHost);
                target_address = _hostEntry.AddressList.FirstOrDefault(findIPv4 => findIPv4.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork);
            }

            Connection.Connect(target_address, _serverPort);
        }

        private void OnConnected()
        {
            ManagedStatus.Report("connected", "connected", true);
            Telemetry.Status("connected");
            BinaryWriter packet = GamePacketFactory.Create(CtosMessage.ExternalAddress);
            packet.Write((UInt32)0); // real_ip, is always 0 in normal client
            packet.WriteUnicodeAutoLength(_serverHost, 255);
            Connection.Send(packet);

            packet = GamePacketFactory.Create(CtosMessage.PlayerInfo);
            packet.WriteUnicode(Username, 20);
            Connection.Send(packet);

            byte[] junk = { 0xCC, 0xCC, 0x00, 0x00, 0x00, 0x00 };
            packet = GamePacketFactory.Create(CtosMessage.JoinGame);
            packet.Write(_proVersion);
            packet.Write(junk);
            packet.WriteUnicode(_roomInfo, 20);
            Connection.Send(packet);
        }

        public void Tick()
        {
            ProcessManagedControls();
            Connection.Update();
            Telemetry.Publish();
        }

        private void ProcessManagedControls()
        {
            if (string.IsNullOrEmpty(_controlDir)) return;
            string requests = Path.Combine(_controlDir, "req");
            string responses = Path.Combine(_controlDir, "res");
            if (!Directory.Exists(requests)) return;
            Directory.CreateDirectory(responses);
            string[] files = Directory.GetFiles(requests, "*.json");
            Array.Sort(files, StringComparer.Ordinal);
            JavaScriptSerializer json = new JavaScriptSerializer();
            for (int i = 0; i < files.Length && i < 8; i++)
            {
                string id = Path.GetFileNameWithoutExtension(files[i]);
                string response = Path.Combine(responses, id + ".json");
                if (File.Exists(response)) continue;
                string error = null;
                try
                {
                    Dictionary<string, object> command = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(files[i], Encoding.UTF8));
                    object commandId;
                    object action;
                    if (!command.TryGetValue("id", out commandId) || Convert.ToString(commandId) != id ||
                        !command.TryGetValue("action", out action)) error = "invalid_command";
                    else if (Convert.ToString(action) == "chat")
                    {
                        object message;
                        command.TryGetValue("message", out message);
                        error = _behavior.ManagedChat(message as string);
                    }
                    else error = _behavior.ManagedControl(Convert.ToString(action));
                }
                catch (Exception) { error = "invalid_command"; }
                string temporary = response + ".tmp";
                File.WriteAllText(temporary, json.Serialize(new { id = id, ok = error == null, error = error }), new UTF8Encoding(false));
                File.Move(temporary, response);
                // The receipt, not a repeated command, is retained for idempotence.
                File.Delete(files[i]);
            }
        }

        internal bool ContainsRoomPassword(string text)
        {
            return !string.IsNullOrEmpty(_roomInfo) && !string.IsNullOrEmpty(text) &&
                text.IndexOf(_roomInfo, StringComparison.Ordinal) >= 0;
        }

        internal string RedactRoomPassword(string text)
        {
            return ContainsRoomPassword(text) ? text.Replace(_roomInfo, "[已隐藏]") : text;
        }

        internal static bool IsValidChat(string message)
        {
            if (string.IsNullOrWhiteSpace(message) || message.Length > 255 || message.Any(char.IsControl)) return false;
            try
            {
                new UnicodeEncoding(false, false, true).GetByteCount(message);
                return true;
            }
            catch (EncoderFallbackException) { return false; }
        }

        public void Chat(string message)
        {
            if (Telemetry.Enabled && (!IsValidChat(message) || ContainsRoomPassword(message))) return;
            using (BinaryWriter chat = GamePacketFactory.Create(CtosMessage.Chat))
            {
                chat.WriteUnicodeAutoLength(message, Telemetry.Enabled ? 256 : 255);
                Connection.Send(chat);
            }
            if (Telemetry.Enabled)
                Telemetry.Chat("chat_sent", "我方提交了一条房间聊天消息。", new { message });
        }

        public void Surrender()
        {
            Connection.Send(CtosMessage.Surrender);
        }

        private void OnDisconnected(Exception error)
        {
            if (error != null)
                ManagedStatus.Error(error.GetType().Name, -1);
            ManagedStatus.Disconnected();
            Telemetry.End("disconnected", "连接已断开。",
                error == null ? null : new { error = error.GetType().Name });
        }

        private void OnPacketReceived(BinaryReader reader)
        {
            _behavior.OnPacket(reader);
        }
    }
}