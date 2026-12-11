// Package samples contains reference devices. They are examples for host
// platforms to adopt, adapt or ignore; none of them acts on the outside
// world, calls a model or uses the network.
package samples

import (
	"encoding/json"
	"fmt"
	"sort"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

// Config is one device instance in a host's JSON configuration.
type Config struct {
	ID     string          `json:"id"`
	Kind   string          `json:"kind"`
	Entity string          `json:"entity,omitempty"`
	Params json.RawMessage `json:"params,omitempty"`
	// State is the desired state: "enabled" (default), "disabled" (not
	// run, state kept) or "retired" (never run again under this id).
	State string `json:"state,omitempty"`
}

// Desired returns the normalized desired state.
func (c Config) Desired() (string, error) {
	switch c.State {
	case "", "enabled":
		return "enabled", nil
	case "disabled", "retired":
		return c.State, nil
	}
	return "", fmt.Errorf("%s: unknown state %q", c.ID, c.State)
}

// Kinds lists the available sample device kinds.
func Kinds() []string {
	ks := make([]string, 0, len(registry))
	for k := range registry {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

var registry = map[string]func(id string, params json.RawMessage) (dev.Device, error){
	"watchdog":   newWatchdog,
	"rate":       newRate,
	"integrator": newIntegrator,
	"threshold":  newThreshold,
}

// Spec turns a config entry into a runtime spec. The factory re-parses the
// params each time so that a restarted device starts from the same config.
func (c Config) Spec() (dev.Spec, error) {
	mk, ok := registry[c.Kind]
	if !ok {
		return dev.Spec{}, fmt.Errorf("unknown device kind %q (have %v)", c.Kind, Kinds())
	}
	if _, err := mk(c.ID, c.Params); err != nil { // validate eagerly
		return dev.Spec{}, fmt.Errorf("%s: %w", c.ID, err)
	}
	var cfg map[string]any
	_ = json.Unmarshal(c.Params, &cfg)
	inc := Incarnation(c.Kind, c.Params)
	return dev.Spec{ID: c.ID, Entity: c.Entity, Config: map[string]any{"kind": c.Kind, "params": cfg},
		Factory: func() (dev.Device, error) {
			d, err := mk(c.ID, c.Params)
			if err == nil {
				d.(incarnated).setIncarnation(inc)
			}
			return d, err
		}}, nil
}

// Incarnation identifies one configuration of a device. It is part of
// every event id the device emits ("<id>.<incarnation>-<n>"), so ids stay
// stable across restarts with the same config (replays are recognisable
// duplicates) but never collide after a config change resets the
// device's counter.
func Incarnation(kind string, params json.RawMessage) string {
	var v any
	_ = json.Unmarshal(params, &v)
	return dev.HashConfig(map[string]any{"kind": kind, "params": v})[:8]
}

type incarnated interface{ setIncarnation(string) }

func (w *Watchdog) setIncarnation(s string)   { w.ids.Prefix = w.id + "." + s }
func (t *Threshold) setIncarnation(s string)  { t.ids.Prefix = t.id + "." + s }
func (r *Rate) setIncarnation(s string)       { r.ids.Prefix = r.id + "." + s }
func (g *Integrator) setIncarnation(s string) { g.ids.Prefix = g.id + "." + s }

func decode(raw json.RawMessage, into any) error {
	if len(raw) == 0 {
		return nil
	}
	return json.Unmarshal(raw, into)
}

// idgen produces "<device id>-<n>" event ids; n survives snapshots.
type idgen struct {
	Prefix string `json:"-"`
	N      int64  `json:"n"`
}

func (g *idgen) next() string {
	g.N++
	return fmt.Sprintf("%s-%d", g.Prefix, g.N)
}

func observeEvent(id, source, typ, entity string, at float64, ref string) dev.Event {
	return dev.Event{ID: id, Source: source, ObservedAt: at, Type: typ,
		Entity: entity, Magnitude: 1, Confidence: 1, EvidenceRef: ref,
		Sensitivity: "public", Tags: []string{"health"}, Schema: dev.SchemaVersion}
}

// DefaultEscalationTTL is how long an escalation stays actionable (seconds).
const DefaultEscalationTTL = 900.0

func withTTL(evs []dev.Event, ttl float64) []dev.Event {
	if ttl > 0 {
		for i := range evs {
			t := ttl
			evs[i].TTL = &t
		}
	}
	return evs
}
