package samples

import (
	"encoding/json"
	"errors"
	"fmt"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

// pruneEvery is how often (in handled events) stateful samples drop
// expired per-entity state.
const pruneEvery = 1024

// Threshold escalates any single event of a watched type at or above a
// magnitude. It is the simplest useful rule and the baseline every smarter
// device should be compared against.
type Threshold struct {
	id      string
	p       thresholdParams
	ids     idgen
	handled int
	State   struct {
		N    int64              `json:"n"`
		Last map[string]float64 `json:"last"`
	}
}

type thresholdParams struct {
	Types         []string `json:"types"`
	MinMagnitude  float64  `json:"min_magnitude"`
	Cooldown      float64  `json:"cooldown"`
	Level         string   `json:"level"`
	EscalationTTL float64  `json:"escalation_ttl"`
}

func newThreshold(id string, raw json.RawMessage) (dev.Device, error) {
	p := thresholdParams{Types: []string{"major_anomaly"}, MinMagnitude: 3,
		Cooldown: 300, Level: dev.LevelLocal, EscalationTTL: DefaultEscalationTTL}
	if err := decode(raw, &p); err != nil {
		return nil, err
	}
	if len(p.Types) == 0 {
		return nil, errors.New("types must not be empty")
	}
	t := &Threshold{id: id, p: p, ids: idgen{Prefix: id}}
	t.State.Last = map[string]float64{}
	return t, nil
}

func (t *Threshold) Manifest() dev.Manifest {
	return dev.Manifest{Kind: "threshold", Version: "1.1.0", Subscribes: t.p.Types,
		Emits: []string{"escalation"}, SafetyClass: dev.Advise, Stateful: true,
		Params: map[string]any{"types": t.p.Types, "min_magnitude": t.p.MinMagnitude,
			"cooldown": t.p.Cooldown, "level": t.p.Level}}
}

func (t *Threshold) Handle(ev dev.Event) []dev.Event {
	if ev.Magnitude < t.p.MinMagnitude {
		return nil
	}
	now := ev.Arrival()
	if last, ok := t.State.Last[ev.Entity]; ok && now-last < t.p.Cooldown {
		return nil
	}
	t.State.Last[ev.Entity] = now
	t.handled++
	if t.handled%pruneEvery == 0 {
		for e, last := range t.State.Last {
			if now-last >= t.p.Cooldown {
				delete(t.State.Last, e)
			}
		}
	}
	return withTTL([]dev.Event{dev.NewEscalation(t.ids.next(), t.id, ev.Entity, now,
		ev.Magnitude, t.p.Level, "threshold", ev.Sensitivity, []string{ev.ID})}, t.p.EscalationTTL)
}

func (t *Threshold) Tick(float64) []dev.Event { return nil }

func (t *Threshold) Snapshot() ([]byte, error) {
	t.State.N = t.ids.N
	return json.Marshal(t.State)
}

func (t *Threshold) Restore(b []byte) error {
	if err := json.Unmarshal(b, &t.State); err != nil {
		return err
	}
	t.ids.N = t.State.N
	if t.State.Last == nil {
		t.State.Last = map[string]float64{}
	}
	return nil
}

// Rate escalates when an entity produces at least Count events of the
// watched types within Window seconds, counting distinct dedup keys only
// (a single flapping sensor does not count as many signals).
type Rate struct {
	id      string
	p       rateParams
	ids     idgen
	handled int
	State   struct {
		N      int64                  `json:"n"`
		Recent map[string][]rateEntry `json:"recent"`
		Last   map[string]float64     `json:"last"`
	}
}

type rateEntry struct {
	At   float64 `json:"at"`
	Key  string  `json:"key"`
	ID   string  `json:"id"`
	Sens string  `json:"sens,omitempty"`
}

type rateParams struct {
	Types         []string `json:"types"`
	Window        float64  `json:"window"`
	Count         int      `json:"count"`
	Cooldown      float64  `json:"cooldown"`
	Level         string   `json:"level"`
	EscalationTTL float64  `json:"escalation_ttl"`
}

func newRate(id string, raw json.RawMessage) (dev.Device, error) {
	p := rateParams{Types: []string{"minor_anomaly"}, Window: 120, Count: 4,
		Cooldown: 300, Level: dev.LevelLocal, EscalationTTL: DefaultEscalationTTL}
	if err := decode(raw, &p); err != nil {
		return nil, err
	}
	if p.Window <= 0 || p.Count < 2 || len(p.Types) == 0 {
		return nil, fmt.Errorf("need window > 0, count >= 2, types non-empty")
	}
	r := &Rate{id: id, p: p, ids: idgen{Prefix: id}}
	r.State.Recent = map[string][]rateEntry{}
	r.State.Last = map[string]float64{}
	return r, nil
}

func (r *Rate) Manifest() dev.Manifest {
	return dev.Manifest{Kind: "rate", Version: "1.1.0", Subscribes: r.p.Types,
		Emits: []string{"escalation"}, SafetyClass: dev.Advise, Stateful: true,
		Params: map[string]any{"types": r.p.Types, "window": r.p.Window,
			"count": r.p.Count, "cooldown": r.p.Cooldown, "level": r.p.Level}}
}

func (r *Rate) Handle(ev dev.Event) []dev.Event {
	now := ev.Arrival()
	q := r.State.Recent[ev.Entity]
	keep := q[:0]
	for _, e := range q {
		if now-e.At <= r.p.Window && e.Key != ev.Key() {
			keep = append(keep, e)
		}
	}
	keep = append(keep, rateEntry{now, ev.Key(), ev.ID, ev.Sensitivity})
	r.State.Recent[ev.Entity] = keep
	r.handled++
	if r.handled%pruneEvery == 0 {
		r.prune(now)
	}
	if len(keep) < r.p.Count {
		return nil
	}
	if last, ok := r.State.Last[ev.Entity]; ok && now-last < r.p.Cooldown {
		return nil
	}
	r.State.Last[ev.Entity] = now
	ids := make([]string, len(keep))
	sens := "public"
	for i, e := range keep {
		ids[i] = e.ID
		sens = dev.MostRestrictive(sens, e.Sens)
	}
	delete(r.State.Recent, ev.Entity)
	return withTTL([]dev.Event{dev.NewEscalation(r.ids.next(), r.id, ev.Entity, now,
		float64(len(keep)), r.p.Level, "rate", sens, ids)}, r.p.EscalationTTL)
}

// prune bounds state for high-cardinality entities: windows that have
// expired and cooldowns that have passed are forgotten.
func (r *Rate) prune(now float64) {
	for e, q := range r.State.Recent {
		if len(q) == 0 || now-q[len(q)-1].At > r.p.Window {
			delete(r.State.Recent, e)
		}
	}
	for e, t := range r.State.Last {
		if now-t >= r.p.Cooldown {
			delete(r.State.Last, e)
		}
	}
}

func (r *Rate) Tick(float64) []dev.Event { return nil }

func (r *Rate) Snapshot() ([]byte, error) {
	r.State.N = r.ids.N
	return json.Marshal(r.State)
}

func (r *Rate) Restore(b []byte) error {
	if err := json.Unmarshal(b, &r.State); err != nil {
		return err
	}
	r.ids.N = r.State.N
	if r.State.Recent == nil {
		r.State.Recent = map[string][]rateEntry{}
	}
	if r.State.Last == nil {
		r.State.Last = map[string]float64{}
	}
	return nil
}
