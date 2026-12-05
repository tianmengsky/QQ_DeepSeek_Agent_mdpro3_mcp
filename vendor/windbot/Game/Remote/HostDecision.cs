using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Web.Script.Serialization;
using WindBot.Game.AI;
using YGOSharp.OCGWrapper.Enums;

namespace WindBot.Game.Remote
{
    internal sealed class HostDecision
    {
        private readonly GameAI _ai;
        private readonly string _controlPath;
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();
        private readonly HashSet<string> _used = new HashSet<string>();
        private readonly Dictionary<string, string> _duelBindings = new Dictionary<string, string>();
        private string _duelId;
        private int _lethalNoticeTurn = -1;

        public HostDecision(GameAI ai, string directory)
        {
            _ai = ai;
            _controlPath = Path.Combine(directory, "host-control.json");
        }

        private Dictionary<string, object> ReadControl()
        {
            try
            {
                using (var file = new FileStream(_controlPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var reader = new StreamReader(file))
                    return _json.Deserialize<Dictionary<string, object>>(reader.ReadToEnd());
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (ArgumentException) { return null; }
            catch (InvalidOperationException) { return null; }
        }

        internal static object Value(Dictionary<string, object> data, string key)
        {
            object value;
            return data != null && data.TryGetValue(key, out value) ? value : null;
        }

        private static string Text(Dictionary<string, object> data, string key)
        {
            return Value(data, key) as string;
        }

        internal static int Number(Dictionary<string, object> data, string key, int fallback = -1)
        {
            object value = Value(data, key);
            return value is int ? (int)value : fallback;
        }

        private static IEnumerable<Dictionary<string, object>> Objects(Dictionary<string, object> data, string key)
        {
            IList list = Value(data, key) as IList;
            return list == null ? Enumerable.Empty<Dictionary<string, object>>() : list.OfType<Dictionary<string, object>>();
        }

        private bool InDuel(Dictionary<string, object> item)
        {
            string id = Text(item, "id");
            if (string.IsNullOrEmpty(id)) return false;
            string duel = Text(item, "duel_id");
            if (string.IsNullOrEmpty(duel) && _duelId != null && !_duelBindings.TryGetValue(id, out duel))
                _duelBindings[id] = duel = _duelId;
            return duel == _duelId;
        }

        private bool ThisTurn(Dictionary<string, object> item)
        {
            int turn = Number(item, "turn");
            return turn == _ai.Duel.Turn || (turn == 0 && _ai.Duel.Turn == 1);
        }

        private IEnumerable<Dictionary<string, object>> Directives(Dictionary<string, object> control)
        {
            return Objects(control, "directives").Where(item => Text(item, "expiry") == "until_revoked" ||
                (InDuel(item) && (Text(item, "expiry") == "this_duel" ||
                 (Text(item, "expiry") == "this_turn" && ThisTurn(item)))));
        }

        private Dictionary<string, object> Takeover(Dictionary<string, object> control, string kind)
        {
            var item = Value(control, "takeover") as Dictionary<string, object>;
            if (string.IsNullOrEmpty(Text(item, "id"))) return null;
            string scope = Text(item, "scope");
            if ((scope == "this_turn" && (!InDuel(item) || !ThisTurn(item))) ||
                (scope == "next_decision" && _used.Contains(Text(item, "id"))) ||
                (scope != "this_turn" && scope != "next_decision" && scope != "kinds" && scope != "until_revoked"))
                return null;
            IList kinds = Value(item, "kinds") as IList;
            return kinds == null || kinds.Count == 0 ? (scope == "kinds" ? null : item) : (kinds.Cast<object>().Any(entry => entry as string == kind) ? item : null);
        }

        private static Dictionary<string, object> Answer(string kind, params object[] fields)
        {
            var answer = new Dictionary<string, object> { { "kind", kind } };
            for (int i = 0; i < fields.Length; i += 2)
                answer[(string)fields[i]] = fields[i + 1];
            return answer;
        }

        private static bool MatchesCard(Dictionary<string, object> option, Dictionary<string, object> directive)
        {
            var args = Value(directive, "params") as Dictionary<string, object>;
            string wanted = Convert.ToString(Value(args, "card"), CultureInfo.InvariantCulture);
            if (string.IsNullOrWhiteSpace(wanted)) return false;
            return string.Equals(wanted, Text(option, "name"), StringComparison.OrdinalIgnoreCase) ||
                string.Equals(wanted, Convert.ToString(Value(option, "id"), CultureInfo.InvariantCulture), StringComparison.Ordinal);
        }

        private static bool ResourceHint(string hint)
        {
            return hint == "discard" || hint == "release" || hint == "tribute" || hint == "to_grave" ||
                hint == "to_deck" || hint == "destroy" || hint == "remove" ||
                (hint ?? "").EndsWith("_material", StringComparison.Ordinal);
        }

        private static bool ProtectedCard(Dictionary<string, object> card, IEnumerable<Dictionary<string, object>> directives)
        {
            return Number(card, "controller") == 0 && directives.Any(d => Text(d, "type") == "keep_card" && MatchesCard(card, d));
        }

        private static bool AttackOption(Dictionary<string, object> option, int index, int target)
        {
            return Text(option, "op") == "attack" && Number(option, "index") == index &&
                (Value(option, "targets") as IList ?? new int[0]).Contains(target);
        }

        private static bool Lethal(Dictionary<string, object> option, int target, Dictionary<string, object> state)
        {
            var enemy = Value(state, "enemy") as Dictionary<string, object>;
            int lp = Number(enemy, "lp", 0);
            int attack = Number(option, "atk", 0);
            if (lp <= 0 || attack < lp) return false;
            if (target < 0) return true;
            var defender = Objects(enemy, "monsters").ElementAtOrDefault(target);
            if (defender == null) return true;
            string position = Text(defender, "pos");
            return position == "FaceUpAttack" && (long)attack - Number(defender, "atk", 0) >= lp;
        }

        private static bool Valid(string kind, Dictionary<string, object> answer, Dictionary<string, object> question)
        {
            if (answer == null || Text(answer, "kind") != kind || answer.ContainsKey("_error")) return false;
            var options = Objects(question, "options").ToArray();
            int index = Number(answer, "index", int.MinValue);
            switch (kind)
            {
                case "idle":
                case "battle":
                    string op = Text(answer, "op");
                    if (kind == "battle" && op == "attack")
                        return options.Any(o => AttackOption(o, index, Number(answer, "target", int.MinValue)));
                    return options.Any(o => Text(o, "op") == op && Number(o, "index") == index);
                case "card":
                    var indices = Value(answer, "indices") as IList;
                    if (indices == null || indices.Cast<object>().Any(i => !(i is int))) return false;
                    var legal = Objects(question, "cards").Select(o => Number(o, "index")).ToArray();
                    if (indices.Count == 0 && Equals(Value(question, "cancelable"), true)) return true;
                    return indices.Count >= Number(question, "min") && indices.Count <= Number(question, "max") &&
                        indices.Cast<int>().Distinct().Count() == indices.Count && indices.Cast<int>().All(legal.Contains);
                case "yesno":
                    return Value(answer, "yes") is bool && (!Equals(Value(question, "must_decline"), true) || Equals(Value(answer, "yes"), false));
                case "chain":
                    bool forced = options.Any(o => Equals(Value(o, "forced"), true));
                    return index == -1 ? !forced : options.Any(o => Number(o, "index") == index &&
                        (!forced || Equals(Value(o, "forced"), true)));
                case "option":
                case "position":
                    return options.Any(o => Number(o, "index") == index);
                default:
                    return false;
            }
        }

        private static Dictionary<string, object> Propose(string kind, Dictionary<string, object> question, string style)
        {
            var options = Objects(question, "options").ToArray();
            switch (kind)
            {
                case "idle":
                case "battle":
                    string[] order = kind == "idle"
                        ? (style == "soft" ? new[] { "set_monster", "set_spell", "activate", "summon", "spsummon", "end", "battle", "repos" }
                            : new[] { "activate", "summon", "spsummon", "battle", "set_monster", "set_spell", "end", "repos" })
                        : (style == "soft" ? new[] { "main2", "end", "activate", "attack" }
                            : new[] { "attack", "activate", "main2", "end" });
                    foreach (string op in order)
                    {
                        var option = options.FirstOrDefault(o => Text(o, "op") == op);
                        if (option == null) continue;
                        if (op == "attack")
                        {
                            IList targets = Value(option, "targets") as IList;
                            if (targets != null && targets.Count > 0)
                                return Answer(kind, "op", op, "index", Number(option, "index"), "target", targets[0]);
                        }
                        else return Answer(kind, "op", op, "index", Number(option, "index"));
                    }
                    break;
                case "card":
                    int min = Number(question, "min");
                    var cards = Objects(question, "cards").Take(Math.Max(0, min)).Select(o => Number(o, "index")).ToArray();
                    if (cards.Length == min || Equals(Value(question, "cancelable"), true))
                        return Answer(kind, "indices", cards.Length == min ? cards : new int[0]);
                    break;
                case "chain":
                    var forced = options.FirstOrDefault(o => Equals(Value(o, "forced"), true));
                    if (forced != null) return Answer(kind, "index", Number(forced, "index"));
                    return Answer(kind, "index", style == "aggressive" && options.Length > 0 ? Number(options[0], "index") : -1);
                case "yesno":
                    return Answer(kind, "yes", style == "aggressive");
                case "position":
                    string position = style == "soft" ? "Defense" : "Attack";
                    var preferred = options.FirstOrDefault(o => (Text(o, "position") ?? "").EndsWith(position, StringComparison.Ordinal));
                    if (preferred != null) return Answer(kind, "index", Number(preferred, "index"));
                    goto case "option";
                case "option":
                    if (options.Length > 0) return Answer(kind, "index", Number(options[0], "index"));
                    break;
            }
            return null;
        }

        private void RefreshDuel()
        {
            if (_duelId == _ai.Game.Telemetry.DuelId) return;
            _lethalNoticeTurn = -1;
            _duelId = _ai.Game.Telemetry.DuelId;
        }

        public IList<ClientCard> KeepTribute(IList<ClientCard> cards, IList<ClientCard> native, int min, int max, bool cancelable, Stopwatch clock)
        {
            long nativeMs = clock.ElapsedMilliseconds;
            RefreshDuel();
            var directives = Directives(ReadControl()).Where(d => Text(d, "type") == "keep_card").ToArray();
            if (directives.Length == 0) return native;
            var targets = cards.Where(c => c != null && c.Controller == 0 && directives.Any(d =>
                MatchesCard(new Dictionary<string, object> { { "id", c.Id }, { "name", c.Name } }, d))).ToArray();
            if (!native.Any(targets.Contains)) return native;
            var expendable = native.Concat(cards).Where(c => c != null && !targets.Contains(c)).Distinct().ToList();
            var alternative = _ai.FindTributeSelection(expendable, min, max);
            if (alternative == null && cancelable) alternative = new List<ClientCard>();
            var actual = alternative ?? native;
            ReportDirectives("tribute", alternative == null ? "no_legal_alternative" : "applied", new List<string> { "keep_card" }, directives,
                Answer("tribute", "indices", native.Select(cards.IndexOf).ToArray()),
                Answer("tribute", "indices", actual.Select(cards.IndexOf).ToArray()), nativeMs, clock);
            return actual;
        }

        public Dictionary<string, object> Resolve(string kind, Dictionary<string, object> question, Dictionary<string, object> state, Dictionary<string, object> native, Stopwatch clock)
        {
            long nativeMs = clock.ElapsedMilliseconds;
            RefreshDuel();
            var control = ReadControl();
            var directives = Directives(control).ToArray();
            var takeover = Takeover(control, kind);
            var candidates = Objects(question, "options").ToArray();
            if (kind == "battle" && _lethalNoticeTurn != _ai.Duel.Turn && candidates.Any(o =>
                    Text(o, "op") == "attack" && ((IList)Value(o, "targets")).Cast<int>().Any(t => Lethal(o, t, state))))
            {
                _lethalNoticeTurn = _ai.Duel.Turn;
                _ai.Game.Telemetry.Emit("lethal_available", "high", "依当前公开信息，一次攻击可能削尽对方生命值。", new { kind });
            }
            if (takeover == null && directives.Length == 0) return null;

            var applied = new List<string>();
            var blocked = new List<string>();
            var options = Objects(question, "options").ToArray();
            if (kind == "idle" || kind == "battle")
            {
                if (directives.Any(d => Text(d, "type") == "no_attack"))
                {
                    string op = kind == "idle" ? "battle" : "attack";
                    if (options.Any(o => Text(o, "op") == op))
                    {
                        if (options.Any(o => Text(o, "op") != op))
                        {
                            options = options.Where(o => Text(o, "op") != op).ToArray();
                            applied.Add("no_attack");
                        }
                        else blocked.Add("no_attack");
                    }
                }
                if (kind == "battle" && directives.Any(d => Text(d, "type") == "no_lethal"))
                {
                    var filtered = new List<Dictionary<string, object>>();
                    bool changed = false;
                    foreach (var option in options)
                    {
                        if (Text(option, "op") != "attack") { filtered.Add(option); continue; }
                        var targets = ((IList)Value(option, "targets")).Cast<int>().ToArray();
                        var allowed = targets.Where(target => !Lethal(option, target, state)).ToArray();
                        changed |= targets.Length != allowed.Length;
                        if (allowed.Length > 0)
                        {
                            var copy = new Dictionary<string, object>(option);
                            copy["targets"] = allowed;
                            filtered.Add(copy);
                        }
                    }
                    if (changed && filtered.Count > 0)
                    {
                        options = filtered.ToArray();
                        applied.Add("no_lethal");
                    }
                    else if (changed) blocked.Add("no_lethal");
                }
                question["options"] = options;
            }
            if (kind == "yesno" && (Number(question, "desc") == 30 || Number(question, "desc") == 31))
            {
                bool noAttack = directives.Any(d => Text(d, "type") == "no_attack");
                bool lethalDirect = Number(question, "desc") == 31 && _ai.PendingAttacker != null &&
                    _ai.Duel.Fields[1].LifePoints > 0 && _ai.PendingAttacker.Attack >= _ai.Duel.Fields[1].LifePoints &&
                    directives.Any(d => Text(d, "type") == "no_lethal");
                if (noAttack || lethalDirect)
                {
                    question["must_decline"] = true;
                    applied.Add(noAttack ? "no_attack" : "no_lethal");
                }
            }
            if (kind == "card" && ResourceHint(Text(question, "hint")))
            {
                var cards = Objects(question, "cards").ToArray();
                var expendable = cards.Where(card => !ProtectedCard(card, directives)).ToArray();
                if (expendable.Length < cards.Length)
                {
                    if (expendable.Length >= Number(question, "min") || Equals(Value(question, "cancelable"), true))
                    {
                        question["cards"] = expendable;
                        applied.Add("keep_card");
                    }
                    else if (!Valid(kind, native, new Dictionary<string, object>(question) { ["cards"] = expendable }))
                        blocked.Add("keep_card");
                }
            }
            var styleDirective = directives.LastOrDefault(d => Text(d, "type") == "style");
            string style = Text(Value(styleDirective, "params") as Dictionary<string, object>, "mode");
            if (style == "soft" && native != null &&
                ((kind == "idle" && Text(native, "op") == "battle" && options.Any(o => Text(o, "op") == "end")) ||
                 (kind == "battle" && Text(native, "op") == "attack" && options.Any(o => Text(o, "op") == "main2" || Text(o, "op") == "end"))))
            {
                applied.Add("style");
                question["options"] = options.Where(o => Text(o, "op") != Text(native, "op")).ToArray();
            }
            else style = null;

            // Preserve the native decision where it still satisfies the active directives.
            var proposal = native;
            if (native != null && !Valid(kind, native, question) && applied.Count > 0)
            {
                if (kind == "card" && Value(native, "indices") is IList)
                {
                    var legal = Objects(question, "cards").Select(o => Number(o, "index")).ToList();
                    var retained = ((IList)Value(native, "indices")).Cast<int>().Where(legal.Contains).Distinct().ToList();
                    var indices = retained.Concat(legal.Except(retained)).Take(Math.Max(Number(question, "min"), retained.Count)).ToArray();
                    proposal = Answer(kind, "indices", indices.Length < Number(question, "min") ? new int[0] : indices);
                }
                else
                {
                    // Prefer a legal phase exit over a speculative activation when waiving an attack.
                    var exit = Objects(question, "options").FirstOrDefault(o => Text(o, "op") == "main2" || Text(o, "op") == "end");
                    proposal = exit == null ? Propose(kind, question, style) : Answer(kind, "op", Text(exit, "op"), "index", Number(exit, "index"));
                }
            }
            if (!Valid(kind, proposal, question)) proposal = null;
            string takeoverId = Text(takeover, "id");
            if (takeover != null)
            {
                int? remaining = _ai.Game.Telemetry.RemainingSeconds;
                object timeout = Value(takeover, "timeout_seconds");
                double seconds = timeout is int || timeout is decimal || timeout is double ? Convert.ToDouble(timeout) : 5;
                if (double.IsInfinity(seconds) || double.IsNaN(seconds)) seconds = 0;
                long requestedMs = (long)(Math.Max(0, Math.Min(60, seconds)) * 1000);
                long availableMs = remaining.HasValue ? Math.Max(0, remaining.Value - 2) * 1000L : 0;
                int budgetMs = (int)Math.Max(0, Math.Min(requestedMs - nativeMs, availableMs));
                bool consumed = Text(takeover, "scope") == "next_decision";
                string result = proposal == null ? "no_proposal" : "no_time";
                int seq = 0;
                long waitMs = 0;
                Dictionary<string, object> answer = null;
                if (budgetMs > 0 && proposal != null)
                {
                    var wait = Stopwatch.StartNew();
                    answer = RemoteBridge.AskHost(kind, question, state, native, proposal, takeoverId, budgetMs, _duelId,
                        () => Text(Takeover(ReadControl(), kind), "id") == takeoverId,
                        (id, deadline) => _ai.Game.Telemetry.Emit("pending_decision", "high", "正在等待本次接管答复。",
                            new { kind, decision_id = id, takeover_id = takeoverId, deadline_utc = deadline.ToString("o"), budget_ms = budgetMs }),
                        out seq, out result);
                    waitMs = wait.ElapsedMilliseconds;
                    if (answer != null && !Valid(kind, answer, question)) { answer = null; result = "invalid_answer"; }
                }
                if (consumed) _used.Add(takeoverId);
                _ai.Game.Telemetry.Emit("takeover_receipt", answer == null ? "high" : "normal",
                    answer == null ? "接管未生效，沿用本地决策。" : "已采用合法的接管答复。",
                    new { kind, decision_id = seq == 0 ? (int?)null : seq, takeover_id = takeoverId, consumed, reason = result,
                        original = native, actual = answer ?? proposal ?? native,
                        wait_ms = waitMs, native_ms = nativeMs, elapsed_ms = clock.ElapsedMilliseconds, budget_ms = budgetMs, remaining_seconds = remaining });
                if (answer != null)
                {
                    ReportDirectives(kind, "no_legal_alternative", blocked, directives, native, answer, nativeMs, clock);
                    if (!Valid(kind, native, question))
                        ReportDirectives(kind, "constrained_takeover", applied, directives, native, answer, nativeMs, clock);
                    return Same(kind, native, answer) ? null : answer;
                }
            }
            var actual = proposal ?? native;
            ReportDirectives(kind, "no_legal_alternative", blocked, directives, native, actual, nativeMs, clock);
            if (proposal != null && !Same(kind, native, proposal))
            {
                ReportDirectives(kind, "applied", applied, directives, native, proposal, nativeMs, clock);
                return proposal;
            }
            return null;
        }

        private void ReportDirectives(string kind, string reason, List<string> types, Dictionary<string, object>[] directives,
            Dictionary<string, object> original, Dictionary<string, object> actual, long nativeMs, Stopwatch clock)
        {
            if (types.Count == 0) return;
            _ai.Game.Telemetry.Emit("directive_receipt", "normal", reason == "no_legal_alternative" ?
                "此处没有符合偏好的合法替代，保留合法决策。" : "已按本地指令限制本次决策。",
                new { kind, reason, original, actual, directives = types,
                    directive_ids = directives.Where(d => types.Contains(Text(d, "type"))).Select(d => Text(d, "id")).ToArray(),
                    native_ms = nativeMs, elapsed_ms = clock.ElapsedMilliseconds });
        }

        private static bool Same(string kind, Dictionary<string, object> first, Dictionary<string, object> second)
        {
            if (first == null || second == null) return first == second;
            if (kind == "card")
            {
                var a = Value(first, "indices") as IList;
                var b = Value(second, "indices") as IList;
                return a != null && b != null && a.Cast<object>().SequenceEqual(b.Cast<object>());
            }
            if (kind == "yesno") return Equals(Value(first, "yes"), Value(second, "yes"));
            if (!Equals(Value(first, "index"), Value(second, "index"))) return false;
            if (kind == "idle" || kind == "battle")
                return Equals(Value(first, "op"), Value(second, "op")) &&
                    (Text(first, "op") != "attack" || Equals(Value(first, "target"), Value(second, "target")));
            return true;
        }
    }
}