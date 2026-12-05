using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace WindBot.Game
{
    // One snapshot per managed client. Only protocol facts, never room passwords or chat text.
    public sealed class ManagedRoomStatus
    {
        private readonly string _path;
        private readonly Dictionary<string, object> _state;

        public ManagedRoomStatus(string path)
        {
            _path = path;
            _state = new Dictionary<string, object>
            {
                { "phase", "starting" }, { "connected", false }, { "joined", false },
                { "deck_uploaded", false }, { "seat", null }, { "is_host", false },
                { "ready_confirmed", false }, { "error", null }, { "players", new object[0] }
            };
            Report("starting");
        }

        public void Report(string phase, params object[] fields)
        {
            if (string.IsNullOrEmpty(_path))
                return;
            if (phase != null)
                _state["phase"] = phase;
            for (int i = 0; i + 1 < fields.Length; i += 2)
                _state[(string)fields[i]] = fields[i + 1];
            _state["updated_at"] = DateTime.UtcNow.ToString("o");
            string temporary = _path + ".tmp";
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(_path)));
            File.WriteAllText(temporary, new JavaScriptSerializer().Serialize(_state), new UTF8Encoding(false));
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    if (File.Exists(_path))
                        File.Replace(temporary, _path, null);
                    else
                        File.Move(temporary, _path);
                    break;
                }
                catch (IOException)
                {
                    if (attempt >= 10) throw;
                    System.Threading.Thread.Sleep(10);
                }
            }
        }

        public void ReportRoom(Room room)
        {
            List<object> players = new List<object>();
            for (int i = 0; i < room.Names.Length; i++)
            {
                if (room.Names[i] != null)
                    players.Add(new { seat = i, name = room.Names[i], ready = room.IsReady[i] });
            }
            Report(null, "players", players, "seat", room.Position < 0 ? (object)null : room.Position,
                "is_host", room.IsHost, "ready_confirmed", room.Position >= 0 && room.IsReady[room.Position]);
        }

        public void Error(object type, int code)
        {
            Report("error", "error", new { type = type, code = code });
        }

        public void Disconnected()
        {
            string phase = (string)_state["phase"];
            Report(phase == "error" || phase == "duel_blocked" || phase == "decision_error" || phase == "ended" ? phase : "disconnected", "connected", false);
        }
    }
}
