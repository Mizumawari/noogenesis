package samples

import (
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

// Watchdog turns the absence of heartbeats into data_gap events and their
// return into data_recovered. Streams are tracked per (source, entity);
// expected streams can be registered up front so that a stream that never
// starts is still reported. Same behaviour as MissingDataDetector in
// noogenesis/events.py (evidence_ref, dedup_key and sensitivity included).
type Watchdog struct {
	id    string
	p     watchdogParams
	ids   idgen
	State struct {
		N    int64              `json:"n"`
		Last map[string]float64 `json:"last"` // key: source "\x1f" entity
		Open map[string]bool    `json:"open"`
		Sens map[string]string  `json:"sens"`
	}
}

type stream struct {
	Source string `json:"source"`
	Entity string `json:"entity"`
}

type watchdogParams struct {
	ExpectedInterval float64  `json:"expected_interval"`
	Tolerance        float64  `json:"tolerance"`
	Type             string   `json:"type"`
	Expected         []stream `json:"expected"`
	Start            float64  `json:"start"`
}

const keySep = "\x1f"

func streamKey(source, entity string) string { return source + keySep + entity }

func splitKey(k string) (string, string) {
	i := strings.Index(k, keySep)
	return k[:i], k[i+len(keySep):]
}

func newWatchdog(id string, raw json.RawMessage) (dev.Device, error) {
	p := watchdogParams{ExpectedInterval: 30, Tolerance: 3, Type: "heartbeat"}
	if err := decode(raw, &p); err != nil {
		return nil, err
	}
	if p.ExpectedInterval <= 0 || p.Tolerance <= 1 {
		return nil, errors.New("expected_interval > 0 and tolerance > 1 required")
	}
	w := &Watchdog{id: id, p: p, ids: idgen{Prefix: id}}
	w.State.Last, w.State.Open, w.State.Sens = map[string]float64{}, map[string]bool{}, map[string]string{}
	for _, s := range p.Expected {
		if s.Source == "" || s.Entity == "" {
			return nil, errors.New("expected streams need source and entity")
		}
		w.State.Last[streamKey(s.Source, s.Entity)] = p.Start
	}
	return w, nil
}

func (w *Watchdog) Manifest() dev.Manifest {
	return dev.Manifest{Kind: "watchdog", Version: "1.1.0",
		Subscribes: []string{w.p.Type}, Emits: []string{"data_gap", "data_recovered"},
		SafetyClass: dev.Observe, Stateful: true, Tick: true,
		Params: map[string]any{"expected_interval": w.p.ExpectedInterval,
			"tolerance": w.p.Tolerance, "type": w.p.Type,
			"expected": w.p.Expected, "start": w.p.Start}}
}

func (w *Watchdog) Handle(ev dev.Event) []dev.Event {
	k := streamKey(ev.Source, ev.Entity)
	w.State.Sens[k] = dev.MostRestrictive(w.State.Sens[k], ev.Sensitivity)
	var out []dev.Event
	if w.State.Open[k] {
		delete(w.State.Open, k)
		out = append(out, w.make("data_recovered", k, ev.Arrival(), 0))
	}
	w.State.Last[k] = ev.Arrival()
	return out
}

func (w *Watchdog) Tick(now float64) []dev.Event {
	limit := w.p.ExpectedInterval * w.p.Tolerance
	keys := make([]string, 0, len(w.State.Last))
	for k := range w.State.Last {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var out []dev.Event
	for _, k := range keys {
		last := w.State.Last[k]
		if !w.State.Open[k] && now-last > limit {
			w.State.Open[k] = true
			out = append(out, w.make("data_gap", k, now, now-last))
		}
	}
	return out
}

func (w *Watchdog) make(typ, k string, at, gap float64) dev.Event {
	source, entity := splitKey(k)
	return dev.Event{ID: w.ids.next(), Source: w.id, ObservedAt: at, Type: typ,
		Entity: entity, Magnitude: 1, Confidence: 1,
		EvidenceRef: fmt.Sprintf("stream=%s;gap_seconds=%.1f", source, gap),
		DedupKey:    fmt.Sprintf("%s:%s:%s", typ, source, entity),
		Sensitivity: dev.MostRestrictive(w.State.Sens[k]),
		Tags:        []string{"health"}, Schema: dev.SchemaVersion}
}

func (w *Watchdog) Snapshot() ([]byte, error) {
	w.State.N = w.ids.N
	return json.Marshal(w.State)
}

func (w *Watchdog) Restore(b []byte) error {
	if err := json.Unmarshal(b, &w.State); err != nil {
		return err
	}
	w.ids.N = w.State.N
	if w.State.Last == nil {
		w.State.Last = map[string]float64{}
	}
	if w.State.Open == nil {
		w.State.Open = map[string]bool{}
	}
	if w.State.Sens == nil {
		w.State.Sens = map[string]string{}
	}
	return nil
}
