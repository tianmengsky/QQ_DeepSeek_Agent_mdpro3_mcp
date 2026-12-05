using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace WindBot.Game.Remote
{
    /// <summary>
    /// File based bridge between the duel client and an external "brain".
    ///
    /// A request is written to  &lt;root&gt;\req\NNNNNN.json  and the client blocks
    /// until the brain drops an answer at  &lt;root&gt;\res\NNNNNN.json  (or the
    /// timeout expires, in which case the caller falls back to the built-in AI).
    /// </summary>
    public static class RemoteBridge
    {
        public static bool Enabled { get; private set; }
        public static string Root { get; private set; }
        public static bool Strict { get; private set; }
        public static Action<string, int> OnDecision;

        public static void RequireExternal(string kind)
        {
            if (Strict) throw new InvalidOperationException("external_decision_invalid:" + kind);
        }

        public static void Unsupported(string kind)
        {
            if (Strict) throw new InvalidOperationException("external_decision_unsupported:" + kind);
        }

        private static int _seq;
        private static int _timeoutMs = 300000;
        private static readonly object _lock = new object();
        private static readonly JavaScriptSerializer _json = new JavaScriptSerializer();

        private static Dictionary<int, string> _hintNames;

        /// <summary>
        /// Human readable name for a hint id (HintMsg is a bag of consts, not an enum).
        /// </summary>
        public static string HintName(int hint)
        {
            if (_hintNames == null)
            {
                Dictionary<int, string> map = new Dictionary<int, string>();
                map[WindBot.Game.AI.HintMsg.Release] = "release";
                map[WindBot.Game.AI.HintMsg.Discard] = "discard";
                map[WindBot.Game.AI.HintMsg.Destroy] = "destroy";
                map[WindBot.Game.AI.HintMsg.Remove] = "remove";
                map[WindBot.Game.AI.HintMsg.ToGrave] = "to_grave";
                map[WindBot.Game.AI.HintMsg.ReturnToHand] = "return_to_hand";
                map[WindBot.Game.AI.HintMsg.AddToHand] = "add_to_hand";
                map[WindBot.Game.AI.HintMsg.ToDeck] = "to_deck";
                map[WindBot.Game.AI.HintMsg.Summon] = "summon";
                map[WindBot.Game.AI.HintMsg.SpSummon] = "special_summon";
                map[WindBot.Game.AI.HintMsg.Set] = "set";
                map[WindBot.Game.AI.HintMsg.FusionMaterial] = "fusion_material";
                map[WindBot.Game.AI.HintMsg.SynchroMaterial] = "synchro_material";
                map[WindBot.Game.AI.HintMsg.XyzMaterial] = "xyz_material";
                map[WindBot.Game.AI.HintMsg.LinkMaterial] = "link_material";
                map[WindBot.Game.AI.HintMsg.Faceup] = "faceup";
                map[WindBot.Game.AI.HintMsg.Facedown] = "facedown";
                map[WindBot.Game.AI.HintMsg.Attack] = "attack";
                map[WindBot.Game.AI.HintMsg.Defense] = "defense";
                map[WindBot.Game.AI.HintMsg.Equip] = "equip";
                map[WindBot.Game.AI.HintMsg.Control] = "control";
                map[WindBot.Game.AI.HintMsg.Confirm] = "confirm";
                map[WindBot.Game.AI.HintMsg.ToField] = "to_field";
                map[WindBot.Game.AI.HintMsg.Self] = "self";
                map[WindBot.Game.AI.HintMsg.Oppo] = "opponent";
                map[WindBot.Game.AI.HintMsg.Tribute] = "tribute";
                map[WindBot.Game.AI.HintMsg.AttackTarget] = "attack_target";
                map[WindBot.Game.AI.HintMsg.Effect] = "effect";
                map[WindBot.Game.AI.HintMsg.Target] = "target";
                map[WindBot.Game.AI.HintMsg.CardType] = "card_type";
                map[WindBot.Game.AI.HintMsg.Option] = "option";
                map[WindBot.Game.AI.HintMsg.Select] = "select";
                map[WindBot.Game.AI.HintMsg.Position] = "position";
                map[WindBot.Game.AI.HintMsg.Zone] = "zone";
                _hintNames = map;
            }

            string name;
            if (_hintNames.TryGetValue(hint, out name))
                return name;
            return "hint_" + hint;
        }

        internal static string HostDirectory { get; private set; }

        public static void Init(bool enabled, string root, int timeoutMs, string hostDirectory = null)
        {
            Enabled = enabled;
            HostDirectory = hostDirectory;
            Strict = hostDirectory == null && Config.GetBool("BrainStrict", false);
            if (Strict && !enabled) throw new InvalidOperationException("external_brain_required");
            Root = root;
            _timeoutMs = timeoutMs > 0 ? timeoutMs : 300000;
            if (!enabled)
                return;

            _json.MaxJsonLength = 32 * 1024 * 1024;
            _json.RecursionLimit = 100;

            string reqDir = Path.Combine(root, "req");
            string resDir = Path.Combine(root, "res");
            Directory.CreateDirectory(reqDir);
            Directory.CreateDirectory(resDir);

            Logger.WriteLine("Remote brain ENABLED, bridge dir: " + root + " timeout " + _timeoutMs + "ms");
        }

        /// <summary>
        /// Ask the brain. Returns null when disabled, timed out or unparseable.
        /// </summary>
        public static Dictionary<string, object> Ask(string kind, Dictionary<string, object> question, Dictionary<string, object> state)
        {
            if (!Enabled)
                return null;

            int seq;
            lock (_lock)
            {
                _seq++;
                seq = _seq;
            }

            string name = seq.ToString("D6") + ".json";
            string reqPath = Path.Combine(Root, "req", name);
            string resPath = Path.Combine(Root, "res", name);

            Dictionary<string, object> request = new Dictionary<string, object>();
            request["seq"] = seq;
            request["kind"] = kind;
            request["question"] = question;
            request["state"] = state;
            request["decision_id"] = seq;
            DateTime deadline = DateTime.UtcNow.AddMilliseconds(_timeoutMs);
            request["created_at"] = DateTime.UtcNow.ToString("o");
            request["deadline_utc"] = deadline.ToString("o");
            if (OnDecision != null) OnDecision("decision", seq);

            try
            {
                WriteAtomic(reqPath, _json.Serialize(request));
            }
            catch (Exception ex)
            {
                Logger.WriteErrorLine("[brain] cannot write request #" + seq, ex);
                return null;
            }

            Logger.WriteLine("[brain] ask #" + seq + " (" + kind + ")");

            while (DateTime.UtcNow < deadline)
            {
                if (File.Exists(resPath))
                {
                    string text = null;
                    try
                    {
                        text = File.ReadAllText(resPath, Encoding.UTF8);
                    }
                    catch (IOException)
                    {
                        Thread.Sleep(80);
                        continue;
                    }
                    if (text != null && text.Trim().Length > 0)
                    {
                        Dictionary<string, object> answer = null;
                        try
                        {
                            answer = _json.Deserialize<Dictionary<string, object>>(text);
                            if (Strict)
                            {
                                object value;
                                if (answer == null || answer.ContainsKey("_error"))
                                    throw new InvalidOperationException("external_decision_failed");
                                if (!answer.TryGetValue("kind", out value) || !string.Equals(Convert.ToString(value), kind, StringComparison.Ordinal))
                                    throw new InvalidOperationException("external_decision_kind_mismatch");
                                if (answer.TryGetValue("seq", out value) && Convert.ToInt32(value) != seq)
                                    throw new InvalidOperationException("external_decision_seq_mismatch");
                                if (answer.TryGetValue("decision_id", out value) && Convert.ToInt32(value) != seq)
                                    throw new InvalidOperationException("external_decision_seq_mismatch");
                                object metadata;
                                if (answer.TryGetValue("_meta", out metadata))
                                {
                                    Dictionary<string, object> meta = metadata as Dictionary<string, object>;
                                    if (meta != null && meta.TryGetValue("seq", out value) && Convert.ToInt32(value) != seq)
                                        throw new InvalidOperationException("external_decision_seq_mismatch");
                                    if (meta != null && meta.TryGetValue("source", out value) && Convert.ToString(value) == "heuristic")
                                        throw new InvalidOperationException("external_decision_non_model_source");
                                }
                            }
                        }
                        catch (Exception ex)
                        {
                            Logger.WriteErrorLine("[brain] bad answer #" + seq, ex);
                            if (Strict) throw new InvalidOperationException("external_decision_invalid_response");
                        }

                        try
                        {
                            string doneDir = Path.Combine(Root, "done");
                            Directory.CreateDirectory(doneDir);
                            File.Move(reqPath, Path.Combine(doneDir, name));
                        }
                        catch (Exception)
                        {
                        }

                        if (answer != null)
                        {
                            if (OnDecision != null) OnDecision("duel", seq);
                            Logger.WriteLine("[brain] answer #" + seq + ": " + text.Trim());
                            return answer;
                        }
                    }
                }
                Thread.Sleep(80);
            }

            Logger.WriteLine("[brain] TIMEOUT #" + seq + " (" + kind + "), " +
                (Strict ? "strict decision stopped" : "falling back to built-in AI"));
            try
            {
                string lostDir = Path.Combine(Root, "timeout");
                Directory.CreateDirectory(lostDir);
                File.Move(reqPath, Path.Combine(lostDir, name));
            }
            catch (Exception)
            {
            }
            if (Strict) throw new InvalidOperationException("external_decision_timeout");
            return null;
        }

        internal static Dictionary<string, object> AskHost(string kind, Dictionary<string, object> question,
            Dictionary<string, object> state, Dictionary<string, object> proposal, Dictionary<string, object> fallback,
            string takeoverId, int budgetMs,
            string duelId, Func<bool> stillActive, Action<int, DateTime> pending, out int seq, out string outcome)
        {
            seq = Interlocked.Increment(ref _seq);
            string name = seq.ToString("D6") + ".json";
            string reqPath = Path.Combine(Root, "req", name);
            string resPath = Path.Combine(Root, "res", name);
            var clock = System.Diagnostics.Stopwatch.StartNew();
            DateTime now = DateTime.UtcNow;
            DateTime deadline = now.AddMilliseconds(budgetMs);
            outcome = "io_error";
            bool published = false;
            try
            {
                WriteAtomic(reqPath, _json.Serialize(new
                {
                    seq, decision_id = seq, kind, question, state, proposal, fallback, takeover_id = takeoverId, duel_id = duelId,
                    created_at = now.ToString("o"), deadline_utc = deadline.ToString("o")
                }));
                published = true;
                pending(seq, deadline);
                while (clock.ElapsedMilliseconds < budgetMs && DateTime.UtcNow < deadline)
                {
                    if (!stillActive()) { outcome = "revoked"; return null; }
                    if (File.Exists(resPath))
                    {
                        string response = File.ReadAllText(resPath, Encoding.UTF8);
                        if (!stillActive()) { outcome = "revoked"; return null; }
                        if (clock.ElapsedMilliseconds >= budgetMs || DateTime.UtcNow >= deadline) break;
                        outcome = "invalid_answer";
                        var answer = _json.Deserialize<Dictionary<string, object>>(response);
                        if (answer == null || answer.ContainsKey("_error") || !Equals(HostDecision.Value(answer, "kind"), kind))
                            return null;
                        var metadata = HostDecision.Value(answer, "_meta") as Dictionary<string, object>;
                        if ((answer.ContainsKey("seq") && HostDecision.Number(answer, "seq") != seq) ||
                            (answer.ContainsKey("takeover_id") && !Equals(HostDecision.Value(answer, "takeover_id"), takeoverId)) ||
                            (answer.ContainsKey("decision_id") && HostDecision.Number(answer, "decision_id") != seq) ||
                            (metadata != null && metadata.ContainsKey("seq") && HostDecision.Number(metadata, "seq") != seq))
                            return null;
                        if (clock.ElapsedMilliseconds >= budgetMs || DateTime.UtcNow >= deadline) break;
                        outcome = "answered";
                        return answer;
                    }
                    Thread.Sleep((int)Math.Min(40, Math.Max(1, budgetMs - clock.ElapsedMilliseconds)));
                }
                outcome = "timeout";
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            catch (ArgumentException) { }
            catch (InvalidOperationException) { }
            finally
            {
                if (published)
                {
                    try
                    {
                        string folder = Path.Combine(Root, outcome == "timeout" ? "timeout" : "done");
                        Directory.CreateDirectory(folder);
                        File.Move(reqPath, Path.Combine(folder, name));
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
            return null;
        }

        private static void WriteAtomic(string path, string text)
        {
            string tmp = path + ".tmp";
            File.WriteAllText(tmp, text, new UTF8Encoding(false));
            if (File.Exists(path))
                File.Delete(path);
            File.Move(tmp, path);
        }
    }
}
