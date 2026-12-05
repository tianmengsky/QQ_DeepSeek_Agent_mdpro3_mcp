using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Web.Script.Serialization;
using YGOSharp.OCGWrapper.Enums;

namespace WindBot.Game
{
    public sealed class HostTelemetry
    {
        private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false);
        private readonly string _dir;
        private readonly string _duels;
        private readonly JavaScriptSerializer _json;
        private readonly Stopwatch _clock = Stopwatch.StartNew();
        private long _seq;
        private long _roomSeq;
        private long _nextSnapshot;
        private long _timeReported;
        private int? _seconds;
        private string _status;
        private string _result;
        private Duel _duel;
        private bool _active;
        private bool _dirty;
        private bool _reportedIoError;

        public bool Enabled { get { return _dir != null; } }
        public string DuelId { get; private set; }
        public int Turn { get { return _duel == null ? 0 : _duel.Turn; } }
        public string Phase { get { return _duel == null || (int)_duel.Phase == 0 ? null : _duel.Phase.ToString(); } }
        public int Player { get { return Turn == 0 ? -1 : _duel.Player; } }
        public int? RemainingSeconds
        {
            get
            {
                return _seconds.HasValue && _active
                    ? (int?)Math.Max(0, _seconds.Value - (int)((_clock.ElapsedMilliseconds - _timeReported) / 1000))
                    : null;
            }
        }

        private readonly Func<string, string> _redact;

        internal HostTelemetry(string dir, Func<string, string> redact)
        {
            if (string.IsNullOrWhiteSpace(dir)) return;
            _redact = redact;
            _dir = Path.GetFullPath(dir);
            _duels = Path.Combine(_dir, "duels");
            _json = new JavaScriptSerializer();
            TryWrite(() =>
            {
                Directory.CreateDirectory(_duels);
                string path = Path.Combine(_dir, "room-events.jsonl");
                if (!File.Exists(path)) return;
                using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Read))
                {
                    // Drop only an incomplete final line from an interrupted write.
                    long end = stream.Length;
                    while (end > 0)
                    {
                        stream.Position = end - 1;
                        if (stream.ReadByte() == '\n') break;
                        end--;
                    }
                    if (end != stream.Length) stream.SetLength(end);
                    stream.Position = 0;
                    using (StreamReader reader = new StreamReader(stream, Utf8))
                        while (reader.ReadLine() != null) _roomSeq++;
                }
            });
            Status("connecting");
        }

        internal void Status(string status)
        {
            if (!Enabled) return;
            _status = status;
            _dirty = true;
            Publish(true);
        }

        internal void Begin()
        {
            if (!Enabled || _active) return;
            DuelId = Guid.NewGuid().ToString("N");
            _seq = 0;
            _seconds = null;
            _result = null;
            _duel = null;
            _active = true;
            Emit("duel_start", "high", "决斗开始。");
            Status("starting");
        }

        internal void Start(Duel duel)
        {
            if (!Enabled) return;
            Begin();
            _duel = duel;
            Status("duel");
        }

        internal void Win(string result, int? winner, int? reason)
        {
            if (!Enabled || !_active) return;
            _result = result;
            string text = result == "win" ? "我方获胜。" : result == "lose" ? "对方获胜。" : result == "draw" ? "本局平局。" : "本局已结束。";
            Emit("duel_result", "high", text, new { result, winner, reason });
            Status("finished");
        }

        internal void End(string status, string text, object fields = null)
        {
            if (!Enabled) return;
            if (_active) Emit("duel_end", "high", text, fields);
            _active = false;
            _seconds = null;
            Status(status);
        }

        internal void SetClock(int player, int? seconds)
        {
            if (!Enabled || !_active) return;
            _seconds = player == 0 ? seconds : null;
            _timeReported = _clock.ElapsedMilliseconds;
            MarkChanged();
        }

        internal void MarkChanged()
        {
            if (Enabled && _active) _dirty = true;
        }

        // Callers supply only explicit public summaries and scalar fields, never packet or card models.
        public void Emit(string type, string importance, string text, object fields = null)
        {
            if (!Enabled || !_active) return;
            Append(Path.Combine(_duels, DuelId + ".jsonl"), DuelId, ref _seq, Turn, type, importance, text, fields);
            _dirty = true;
        }

        internal void Chat(string type, string text, object fields)
        {
            if (!Enabled) return;
            if (_active) Emit(type, "normal", text, fields);
            else Append(Path.Combine(_dir, "room-events.jsonl"), null, ref _roomSeq, 0, type, "normal", text, fields);
        }

        private void Append(string path, string id, ref long seq, int turn, string type, string importance, string text, object fields)
        {
            long next = seq + 1;
            if (TryWrite(() =>
            {
                byte[] bytes = Utf8.GetBytes(_json.Serialize(new
                {
                    duel_id = id, seq = next, time = Now(), turn, type, importance, text,
                    fields = fields ?? new System.Collections.Generic.Dictionary<string, object>()
                }) + "\n");
                using (FileStream stream = new FileStream(path, FileMode.OpenOrCreate, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete))
                {
                    long offset = stream.Seek(0, SeekOrigin.End);
                    try
                    {
                        stream.Write(bytes, 0, bytes.Length);
                        stream.Flush(true);
                    }
                    catch (IOException)
                    {
                        // Preserve complete JSONL records if the local write failed part way through.
                        stream.SetLength(offset);
                        throw;
                    }
                }
            })) seq = next;
        }

        internal void Publish(bool force = false)
        {
            if (!Enabled || !_dirty || (!force && _clock.ElapsedMilliseconds < _nextSnapshot)) return;
            _nextSnapshot = _clock.ElapsedMilliseconds + 100;
            string target = Path.Combine(_dir, "host-state.json");
            string temporary = target + ".tmp";
            if (TryWrite(() =>
            {
                File.WriteAllText(temporary, _json.Serialize(new
                {
                    duel_id = DuelId, seq = _seq, updated_at = Now(), turn = Turn, phase = Phase,
                    player = Player < 0 ? (int?)null : Player,
                    lp = _duel == null ? null : _duel.Fields.Select(f => f.LifePoints).ToArray(),
                    zones = _duel == null ? null : _duel.Fields.Select((field, index) => ZoneSummary(field, index == 0)).ToArray(),
                    status = _status, result = _result, remaining_seconds = RemainingSeconds
                }), Utf8);
                if (File.Exists(target)) File.Replace(temporary, target, null);
                else File.Move(temporary, target);
            })) _dirty = false;
        }

        private bool TryWrite(Action write)
        {
            try
            {
                write();
                return true;
            }
            catch (IOException ex) { ReportError(ex); }
            catch (UnauthorizedAccessException ex) { ReportError(ex); }
            return false;
        }

        private void ReportError(Exception error)
        {
            if (_reportedIoError) return;
            _reportedIoError = true;
            Logger.WriteLine("Host telemetry write failed: " + error.GetType().Name);
        }

        private static string Now()
        {
            return DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture);
        }

        private object ZoneSummary(ClientField field, bool local)
        {
            var summary = new Dictionary<string, object>
            {
                { "hand", field.Hand.Count }, { "deck", field.Deck.Count }, { "extra", field.ExtraDeck.Count },
                { "monster", field.MonsterZone.Count(c => c != null) }, { "spell", field.SpellZone.Count(c => c != null) },
                { "grave", field.Graveyard.Count }, { "banished", field.Banished.Count },
                { "public_cards", field.MonsterZone.Concat(field.SpellZone).Concat(field.Graveyard).Concat(field.Banished)
                    .Where(IsPublic).Select(c => new
                    {
                        id = c.Id, name = _redact(c.Name), zone = c.Location.ToString(), slot = c.Sequence,
                        position = ((CardPosition)c.Position).ToString(),
                        attack = c.Location == CardLocation.MonsterZone ? (int?)c.Attack : null,
                        defense = c.Location == CardLocation.MonsterZone ? (int?)c.Defense : null
                    }).ToArray() },
                { "hidden_slots", field.MonsterZone.Concat(field.SpellZone)
                    .Where(c => c != null && (c.Position & (int)CardPosition.FaceDown) != 0)
                    .Select(c => new { zone = c.Location.ToString(), slot = c.Sequence }).ToArray() }
            };
            if (local)
                summary["hand_cards"] = field.Hand.Where(c => c != null && c.Id > 0)
                    .Select(c => new { id = c.Id, name = _redact(c.Name) }).ToArray();
            return summary;
        }

        internal static bool IsPublic(ClientCard card)
        {
            return card != null && card.Id > 0 && IsPublicLocation(card.Location, card.Position);
        }

        internal static bool IsPublicLocation(CardLocation location, int position)
        {
            if ((position & (int)CardPosition.FaceDown) != 0) return false;
            if (location == CardLocation.Grave) return true;
            return (position & (int)CardPosition.FaceUp) != 0 &&
                (location == CardLocation.MonsterZone || location == CardLocation.SpellZone || location == CardLocation.Removed);
        }

        internal static string Side(int player)
        {
            return player == 0 ? "我方" : player == 1 ? "对方" : "玩家";
        }

        internal static string PhaseText(DuelPhase phase)
        {
            switch (phase)
            {
                case DuelPhase.Draw: return "抽卡阶段";
                case DuelPhase.Standby: return "准备阶段";
                case DuelPhase.Main1: return "主要阶段一";
                case DuelPhase.BattleStart: return "战斗阶段开始";
                case DuelPhase.BattleStep: return "战斗步骤";
                case DuelPhase.Damage: return "伤害步骤";
                case DuelPhase.DamageCal: return "伤害计算";
                case DuelPhase.Battle: return "战斗阶段";
                case DuelPhase.Main2: return "主要阶段二";
                case DuelPhase.End: return "结束阶段";
                default: return "新阶段";
            }
        }
    }
}
