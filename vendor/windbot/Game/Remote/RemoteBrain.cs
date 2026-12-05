using System;
using System.Collections.Generic;
using System.Linq;
using WindBot.Game.AI;
using YGOSharp.OCGWrapper.Enums;

namespace WindBot.Game.Remote
{
    /// <summary>
    /// Builds a compact snapshot of the duel and turns each decision point into a
    /// question for the external brain. Every Try* helper returns false when the
    /// brain is disabled / silent / answers something unusable, so the caller can
    /// fall back to the built-in AI.
    /// </summary>
    public static class RemoteBrain
    {
        // ---------- state ----------

        public static Dictionary<string, object> Snapshot(Duel duel)
        {
            Dictionary<string, object> d = new Dictionary<string, object>();
            d["turn"] = duel.Turn;
            d["phase"] = duel.Phase.ToString();
            d["me"] = Side(duel.Fields[0], false);
            d["enemy"] = Side(duel.Fields[1], RemoteBridge.HostDirectory != null);
            if (duel.CurrentChain != null && duel.CurrentChain.Count > 0)
            {
                List<Dictionary<string, object>> chain = new List<Dictionary<string, object>>();
                for (int i = 0; i < duel.CurrentChain.Count; i++)
                {
                    ClientCard c = duel.CurrentChain[i];
                    Dictionary<string, object> link = Card(c);
                    link["link"] = i + 1;
                    chain.Add(link);
                }
                d["chain"] = chain;
            }
            return d;
        }

        private static List<object> Cards(IList<ClientCard> list, bool opponent = false)
        {
            List<object> result = new List<object>();
            if (list == null)
                return result;
            for (int i = 0; i < list.Count; i++)
                result.Add(Card(list[i], opponent));
            return result;
        }

        private static Dictionary<string, object> Side(ClientField field, bool opponent)
        {
            Dictionary<string, object> d = new Dictionary<string, object>();
            d["lp"] = field.LifePoints;
            if (opponent)
                d["handCount"] = field.Hand.Count;
            else
                d["hand"] = Cards(field.Hand);
            d["gy"] = Cards(field.Graveyard, opponent);
            d["banished"] = Cards(field.Banished, opponent);
            d["deckCount"] = field.Deck == null ? 0 : field.Deck.Count;
            d["extraCount"] = field.ExtraDeck == null ? 0 : field.ExtraDeck.Count;

            List<object> monsters = new List<object>();
            for (int i = 0; i < field.MonsterZone.Length; i++)
            {
                ClientCard c = field.MonsterZone[i];
                if (c == null)
                    continue;
                Dictionary<string, object> card = Card(c, opponent);
                card["zone"] = i;
                monsters.Add(card);
            }
            d["monsters"] = monsters;

            List<object> spells = new List<object>();
            for (int i = 0; i < field.SpellZone.Length; i++)
            {
                ClientCard c = field.SpellZone[i];
                if (c == null)
                    continue;
                Dictionary<string, object> card = Card(c, opponent);
                card["zone"] = i;
                spells.Add(card);
            }
            d["spells"] = spells;
            return d;
        }

        private static bool HideCard(ClientCard card, bool opponent = false)
        {
            return RemoteBridge.HostDirectory != null && (opponent || card.Controller != 0) && !HostTelemetry.IsPublic(card);
        }

        private static Dictionary<string, object> Card(ClientCard c, bool opponent = false)
        {
            Dictionary<string, object> d = new Dictionary<string, object>();
            if (c == null)
                return d;
            d["controller"] = opponent ? 1 : c.Controller;
            d["pos"] = ((CardPosition)c.Position).ToString();
            d["loc"] = ((CardLocation)c.Location).ToString();
            d["seq"] = c.Sequence;
            if (HideCard(c, opponent))
            {
                d["hidden"] = true;
                return d;
            }
            d["id"] = c.Id;
            d["name"] = c.Name;
            d["atk"] = c.Attack;
            d["def"] = c.Defense;
            d["lv"] = c.Level;
            d["type"] = CardTypeText(c);
            return d;
        }

        private static string CardTypeText(ClientCard c)
        {
            int t = c.Type;
            if ((t & (int)CardType.Monster) != 0)
            {
                string s = "monster";
                if ((t & (int)CardType.Fusion) != 0) s = "fusion";
                else if ((t & (int)CardType.Synchro) != 0) s = "synchro";
                else if ((t & (int)CardType.Xyz) != 0) s = "xyz";
                else if ((t & (int)CardType.Link) != 0) s = "link";
                else if ((t & (int)CardType.Ritual) != 0) s = "ritual";
                else if ((t & (int)CardType.Pendulum) != 0) s = "pendulum";
                else if ((t & (int)CardType.Effect) != 0) s = "effect monster";
                else s = "normal monster";
                return s;
            }
            if ((t & (int)CardType.Spell) != 0)
                return "spell";
            if ((t & (int)CardType.Trap) != 0)
                return "trap";
            return "card";
        }

        // ---------- question helpers ----------

        private static Dictionary<string, object> Option(string op, int index, ClientCard card, string note)
        {
            Dictionary<string, object> o = new Dictionary<string, object>();
            o["op"] = op;
            o["index"] = index;
            if (card != null && !HideCard(card))
            {
                o["name"] = card.Name;
                o["id"] = card.Id;
            }
            if (note != null)
                o["note"] = note;
            return o;
        }

        private static bool AskOk(Dictionary<string, object> answer, string kind)
        {
            if (answer == null)
                return false;
            object k;
            if (answer.TryGetValue("kind", out k) && k != null)
                return string.Equals(k.ToString(), kind, StringComparison.OrdinalIgnoreCase);
            return true;
        }

        private static int Int(Dictionary<string, object> d, string key, int fallback)
        {
            object value;
            if (RemoteBridge.Strict && (d == null || !d.TryGetValue(key, out value) || !(value is int)))
                throw new InvalidOperationException("external_decision_invalid_integer:" + key);
            object v;
            if (d != null && d.TryGetValue(key, out v) && v != null)
            {
                try
                {
                    return Convert.ToInt32(v);
                }
                catch (Exception)
                {
                    return fallback;
                }
            }
            return fallback;
        }

        private static string Str(Dictionary<string, object> d, string key)
        {
            object v;
            if (d != null && d.TryGetValue(key, out v) && v != null)
                return v.ToString();
            return null;
        }

        private static bool Bool(Dictionary<string, object> d, string key, bool fallback)
        {
            object value;
            if (RemoteBridge.Strict && (d == null || !d.TryGetValue(key, out value) || !(value is bool)))
                throw new InvalidOperationException("external_decision_invalid_boolean:" + key);
            object v;
            if (d != null && d.TryGetValue(key, out v) && v != null)
            {
                if (v is bool)
                    return (bool)v;
                string s = v.ToString();
                return string.Equals(s, "true", StringComparison.OrdinalIgnoreCase) || s == "1";
            }
            return fallback;
        }

        private static List<int> IntList(Dictionary<string, object> d, string key)
        {
            List<int> result = new List<int>();
            object v;
            if (d == null || !d.TryGetValue(key, out v) || v == null)
            {
                RemoteBridge.RequireExternal("indices");
                return result;
            }
            if (RemoteBridge.Strict && !(v is System.Collections.IList))
                throw new InvalidOperationException("external_decision_invalid_indices");
            System.Collections.IEnumerable seq = v as System.Collections.IEnumerable;
            if (seq == null)
                return result;
            foreach (object item in seq)
            {
                if (RemoteBridge.Strict && !(item is int))
                    throw new InvalidOperationException("external_decision_invalid_indices");
                try
                {
                    result.Add(Convert.ToInt32(item));
                }
                catch (Exception)
                {
                }
            }
            return result;
        }

        public static int AskIndexed(string kind, Dictionary<string, object> state)
        {
            List<object> options = new List<object>();
            if (kind == "rps")
            {
                options.Add(new { index = 1, name = "scissors" });
                options.Add(new { index = 2, name = "rock" });
                options.Add(new { index = 3, name = "paper" });
            }
            else
            {
                options.Add(new { index = 0, name = "go_second" });
                options.Add(new { index = 1, name = "go_first" });
            }
            Dictionary<string, object> question = new Dictionary<string, object>();
            question["options"] = options;
            question["prompt"] = kind == "rps" ? "Choose scissors=1, rock=2, paper=3." : "Choose second=0 or first=1.";
            Dictionary<string, object> answer = RemoteBridge.Ask(kind, question, state);
            int index = Int(answer, "index", -1);
            if (!AskOk(answer, kind) || (kind == "rps" ? index < 1 || index > 3 : index < 0 || index > 1))
                throw new InvalidOperationException("external_decision_invalid:" + kind);
            return index;
        }

        private static Dictionary<string, object> Ask<T>(GameAI ai, string kind, Dictionary<string, object> question,
            Func<T> native, Func<T, Dictionary<string, object>> encode, out T result, bool includeState = true, bool restoreQueues = false)
        {
            var state = includeState || ai.Host != null ? Snapshot(ai.Duel) : null;
            result = default(T);
            if (ai.Host == null)
                return RemoteBridge.Ask(kind, question, state);

            Action restore = restoreQueues ? ai.PreserveHostQueues() : null;
            var clock = System.Diagnostics.Stopwatch.StartNew();
            result = native();
            var proposal = encode(result);
            if (proposal != null) proposal["kind"] = kind;
            var answer = ai.Host.Resolve(kind, question, state, proposal, clock);
            if (answer != null && restore != null) restore();
            return answer;
        }

        private static Dictionary<string, object> Index(int index)
        {
            return new Dictionary<string, object> { { "index", index } };
        }

        private static Dictionary<string, object> MainProposal(MainPhase main, MainPhaseAction action)
        {
            string op;
            IList<ClientCard> cards;
            switch (action.Action)
            {
                case MainPhaseAction.MainAction.Summon: op = "summon"; cards = main.SummonableCards; break;
                case MainPhaseAction.MainAction.SpSummon: op = "spsummon"; cards = main.SpecialSummonableCards; break;
                case MainPhaseAction.MainAction.Repos: op = "repos"; cards = main.ReposableCards; break;
                case MainPhaseAction.MainAction.SetMonster: op = "set_monster"; cards = main.MonsterSetableCards; break;
                case MainPhaseAction.MainAction.SetSpell: op = "set_spell"; cards = main.SpellSetableCards; break;
                case MainPhaseAction.MainAction.Activate: op = "activate"; cards = main.ActivableCards; break;
                case MainPhaseAction.MainAction.ToBattlePhase: return Option("battle", 0, null, null);
                case MainPhaseAction.MainAction.ToEndPhase: return Option("end", 0, null, null);
                default: return null;
            }
            for (int i = 0; i < cards.Count; i++)
            {
                int wire = op == "activate" ? cards[i].ActionActivateIndex[main.ActivableDescs[i]] : cards[i].ActionIndex[(int)action.Action];
                if (wire == action.Index) return Option(op, i, null, null);
            }
            return null;
        }

        private static Dictionary<string, object> BattleProposal(GameAI ai, BattlePhase battle, BattlePhaseAction action)
        {
            if (action.Action == BattlePhaseAction.BattleAction.ToEndPhase) return Option("end", 0, null, null);
            if (action.Action == BattlePhaseAction.BattleAction.ToMainPhaseTwo) return Option("main2", 0, null, null);
            bool attack = action.Action == BattlePhaseAction.BattleAction.Attack;
            IList<ClientCard> cards = attack ? battle.AttackableCards : battle.ActivableCards;
            for (int i = 0; i < cards.Count; i++)
            {
                if (cards[i].ActionIndex[(int)action.Action] != action.Index) continue;
                var result = Option(attack ? "attack" : "activate", i, null, null);
                if (attack)
                    result["target"] = ai.PendingAttackTarget == null ? -1 : ai.Duel.Fields[1].GetMonsters().IndexOf(ai.PendingAttackTarget);
                return result;
            }
            return null;
        }

        // ---------- decision points ----------

        public static bool TryIdle(GameAI ai, MainPhase main, out MainPhaseAction action, Func<MainPhaseAction> native)
        {
            action = null;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> options = new List<object>();
            int i;
            for (i = 0; i < main.ActivableCards.Count; i++)
                options.Add(Option("activate", i, main.ActivableCards[i], null));
            for (i = 0; i < main.SummonableCards.Count; i++)
                options.Add(Option("summon", i, main.SummonableCards[i], null));
            for (i = 0; i < main.SpecialSummonableCards.Count; i++)
                options.Add(Option("spsummon", i, main.SpecialSummonableCards[i], null));
            for (i = 0; i < main.MonsterSetableCards.Count; i++)
                options.Add(Option("set_monster", i, main.MonsterSetableCards[i], null));
            for (i = 0; i < main.SpellSetableCards.Count; i++)
                options.Add(Option("set_spell", i, main.SpellSetableCards[i], null));
            for (i = 0; i < main.ReposableCards.Count; i++)
                options.Add(Option("repos", i, main.ReposableCards[i], null));

            if (main.CanBattlePhase)
                options.Add(Option("battle", 0, null, "go to battle phase"));
            if (main.CanEndPhase)
                options.Add(Option("end", 0, null, "go to end phase"));

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Main phase: pick exactly one action.";
            question["options"] = options;

            Dictionary<string, object> answer = Ask(ai, "idle", question, native, value => MainProposal(main, value), out action, restoreQueues: true);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "idle"))
                return false;

            string op = Str(answer, "op");
            if (op == null)
                return false;
            int index = Int(answer, "index", 0);

            if (op == "activate" && index >= 0 && index < main.ActivableCards.Count)
            {
                ClientCard card = main.ActivableCards[index];
                action = new MainPhaseAction(MainPhaseAction.MainAction.Activate, card.ActionActivateIndex[main.ActivableDescs[index]]);
                return true;
            }
            if (op == "summon" && index >= 0 && index < main.SummonableCards.Count)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.Summon, main.SummonableCards[index].ActionIndex);
                return true;
            }
            if (op == "spsummon" && index >= 0 && index < main.SpecialSummonableCards.Count)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.SpSummon, main.SpecialSummonableCards[index].ActionIndex);
                return true;
            }
            if (op == "set_monster" && index >= 0 && index < main.MonsterSetableCards.Count)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.SetMonster, main.MonsterSetableCards[index].ActionIndex);
                return true;
            }
            if (op == "set_spell" && index >= 0 && index < main.SpellSetableCards.Count)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.SetSpell, main.SpellSetableCards[index].ActionIndex);
                return true;
            }
            if (op == "repos" && index >= 0 && index < main.ReposableCards.Count)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.Repos, main.ReposableCards[index].ActionIndex);
                return true;
            }
            if (op == "battle" && main.CanBattlePhase)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.ToBattlePhase);
                return true;
            }
            if (op == "end" && main.CanEndPhase)
            {
                action = new MainPhaseAction(MainPhaseAction.MainAction.ToEndPhase);
                return true;
            }
            return false;
        }

        public static bool TryBattle(GameAI ai, BattlePhase battle, out BattlePhaseAction action, Func<BattlePhaseAction> native)
        {
            action = null;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> options = new List<object>();
            int i;
            for (i = 0; i < battle.ActivableCards.Count; i++)
                options.Add(Option("activate", i, battle.ActivableCards[i], null));
            for (i = 0; i < battle.AttackableCards.Count; i++)
            {
                Dictionary<string, object> o = Option("attack", i, battle.AttackableCards[i], null);
                if (!HideCard(battle.AttackableCards[i])) o["atk"] = battle.AttackableCards[i].Attack;
                if (ai.Host != null)
                {
                    var targets = Enumerable.Range(0, ai.Duel.Fields[1].GetMonsters().Count).ToList();
                    if (battle.AttackableCards[i].CanDirectAttack) targets.Add(-1);
                    o["targets"] = targets;
                }
                options.Add(o);
            }
            if (battle.CanMainPhaseTwo)
                options.Add(Option("main2", 0, null, "go to main phase 2"));
            if (battle.CanEndPhase)
                options.Add(Option("end", 0, null, "end the turn"));

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Battle phase: pick exactly one action. For 'attack', set target to the enemy monster index (enemy.monsters array) or -1 for a direct attack.";
            question["options"] = options;

            Dictionary<string, object> answer = Ask(ai, "battle", question, native, value => BattleProposal(ai, battle, value), out action, restoreQueues: true);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "battle"))
                return false;

            string op = Str(answer, "op");
            if (op == null)
                return false;
            int index = Int(answer, "index", 0);

            if (op == "activate" && index >= 0 && index < battle.ActivableCards.Count)
            {
                ClientCard card = battle.ActivableCards[index];
                action = new BattlePhaseAction(BattlePhaseAction.BattleAction.Activate, card.ActionIndex);
                return true;
            }
            if (op == "attack" && index >= 0 && index < battle.AttackableCards.Count)
            {
                ClientCard attacker = battle.AttackableCards[index];
                ClientCard target = null;
                int targetIndex = Int(answer, "target", -1);
                List<ClientCard> defenders = new List<ClientCard>(ai.Duel.Fields[1].GetMonsters());
                if (targetIndex < -1 || targetIndex >= defenders.Count) return false;
                if (targetIndex >= 0 && targetIndex < defenders.Count)
                    target = defenders[targetIndex];
                action = ai.Attack(attacker, target);
                return true;
            }
            if (op == "main2" && battle.CanMainPhaseTwo)
            {
                action = new BattlePhaseAction(BattlePhaseAction.BattleAction.ToMainPhaseTwo);
                return true;
            }
            if (op == "end" && battle.CanEndPhase)
            {
                action = new BattlePhaseAction(BattlePhaseAction.BattleAction.ToEndPhase);
                return true;
            }
            return false;
        }

        public static bool TrySelectCard(GameAI ai, IList<ClientCard> cards, int min, int max, int hint, bool cancelable, out IList<ClientCard> result, Func<IList<ClientCard>> native)
        {
            result = null;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> options = new List<object>();
            for (int i = 0; i < cards.Count; i++)
            {
                Dictionary<string, object> o = Card(cards[i]);
                o["index"] = i;
                options.Add(o);
            }

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Select cards: answer {\"indices\":[...]} with between " + min + " and " + max + " cards" + (cancelable ? " (empty list = cancel)" : " (cannot cancel)") + ".";
            question["min"] = min;
            question["max"] = max;
            question["hint"] = RemoteBridge.HintName(hint);
            question["cancelable"] = cancelable;
            question["cards"] = options;

            Dictionary<string, object> answer = Ask(ai, "card", question, native, value => value == null ? null :
                new Dictionary<string, object> { { "indices", value.Select(cards.IndexOf).ToArray() } }, out result);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "card"))
                return false;

            List<int> indices = IntList(answer, "indices");
            if (indices.Count == 0 && cancelable)
            {
                result = new List<ClientCard>();
                return true;
            }
            if (indices.Count == 0 && !cancelable && min > 0)
                return false;
            if (indices.Count < min || indices.Count > max)
                return false;

            List<ClientCard> picked = new List<ClientCard>();
            for (int i = 0; i < indices.Count; i++)
            {
                int idx = indices[i];
                if (idx < 0 || idx >= cards.Count)
                    return false;
                if (picked.Contains(cards[idx]))
                    return false;
                picked.Add(cards[idx]);
            }
            result = picked;
            return true;
        }

        public static bool TryChain(GameAI ai, IList<ClientCard> cards, IList<int> descs, IList<bool> forces, out int index, Func<int> native)
        {
            index = -1;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> options = new List<object>();
            for (int i = 0; i < cards.Count; i++)
            {
                Dictionary<string, object> o = Option("chain", i, cards[i], null);
                if (descs != null && i < descs.Count && !HideCard(cards[i]))
                    o["desc"] = descs[i];
                if (forces != null && i < forces.Count)
                    o["forced"] = forces[i];
                options.Add(o);
            }

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Chain: answer {\"index\":k} to chain option k, or {\"index\":-1} to pass.";
            question["options"] = options;

            Dictionary<string, object> answer = Ask(ai, "chain", question, native, Index, out index, restoreQueues: true);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "chain"))
                return false;

            int idx = Int(answer, "index", -2);
            if (idx == -2)
                return false;
            if (idx < -1 || idx >= cards.Count)
                return false;
            if (idx == -1 && forces != null)
                for (int i = 0; i < forces.Count; i++)
                    if (forces[i]) return false;
            index = idx;
            return true;
        }

        public static bool TryYesNo(GameAI ai, int desc, out bool yes, Func<bool> native)
        {
            yes = false;
            if (!RemoteBridge.Enabled)
                return false;

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Answer yes or no: {\"yes\":true} / {\"yes\":false}.";
            question["desc"] = desc;

            Dictionary<string, object> answer = Ask(ai, "yesno", question, native, value =>
                new Dictionary<string, object> { { "yes", value } }, out yes);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "yesno"))
                return false;
            yes = Bool(answer, "yes", false);
            return true;
        }

        public static bool TryOption(GameAI ai, IList<int> options, out int index, Func<int> native)
        {
            index = -1;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> list = new List<object>();
            for (int i = 0; i < options.Count; i++)
            {
                Dictionary<string, object> o = new Dictionary<string, object>();
                o["index"] = i;
                o["value"] = options[i];
                list.Add(o);
            }

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Option: answer {\"index\":k} with the option index.";
            question["options"] = list;

            Dictionary<string, object> answer = Ask(ai, "option", question, native, Index, out index);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "option"))
                return false;
            int idx = Int(answer, "index", -1);
            if (idx < 0 || idx >= options.Count)
                return false;
            index = idx;
            return true;
        }

        public static bool TryPosition(GameAI ai, int cardId, IList<CardPosition> positions, out CardPosition position, Func<CardPosition> native)
        {
            position = 0;
            if (!RemoteBridge.Enabled)
                return false;

            List<object> list = new List<object>();
            for (int i = 0; i < positions.Count; i++)
            {
                Dictionary<string, object> o = new Dictionary<string, object>();
                o["index"] = i;
                o["position"] = positions[i].ToString();
                list.Add(o);
            }

            Dictionary<string, object> question = new Dictionary<string, object>();
            question["prompt"] = "Battle position: answer {\"index\":k}.";
            question["cardId"] = cardId;
            question["options"] = list;

            Dictionary<string, object> answer = Ask(ai, "position", question, native, value => Index(positions.IndexOf(value)), out position, false);
            if (ai.Host != null && answer == null) return true;
            if (!AskOk(answer, "position"))
                return false;
            int idx = Int(answer, "index", -1);
            if (idx < 0 || idx >= positions.Count)
                return false;
            position = positions[idx];
            return true;
        }
    }
}
