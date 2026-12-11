package samples

import (
	"encoding/json"
	"errors"
	"math"
	"sort"

	dev "github.com/Mizumawari/noogenesis/devices/go/device"
)

// Integrator is the leaky-integrator salience device from
// docs/ARCHITECTURE.md, ported from noogenesis/salience.py: per-entity
// activation with decay, novelty discount, hysteresis and cooldown.
// The quota is the host's job (it sees all devices), not the device's.
type Integrator struct {
	id      string
	p       integratorParams
	ids     idgen
	handled int
	State   integratorState
}

type integratorParams struct {
	Weights        map[string]float64 `json:"weights"`
	Tau            float64            `json:"tau"`
	ThresholdOn    float64            `json:"threshold_on"`
	ThresholdOff   float64            `json:"threshold_off"`
	Cooldown       float64            `json:"cooldown"`
	NoveltyHorizon float64            `json:"novelty_horizon"`
	Level          string             `json:"level"`
	EscalationTTL  float64            `json:"escalation_ttl"`
}

type integratorState struct {
	N        int64                `json:"n"`
	Act      map[string]float64   `json:"act"`
	T        map[string]float64   `json:"t"`
	Disarmed map[string]bool      `json:"disarmed"`
	LastFire map[string]float64   `json:"last_fire"`
	Seen     map[string][]float64 `json:"seen"`
	Triggers map[string][]string  `json:"triggers"`
	Sens     map[string]string    `json:"sens"`
}

func newIntegrator(id string, raw json.RawMessage) (dev.Device, error) {
	p := integratorParams{
		Weights: map[string]float64{"major_anomaly": 1, "minor_anomaly": 1, "data_gap": 3.5},
		Tau:     120, ThresholdOn: 3, ThresholdOff: 1, Cooldown: 300,
		NoveltyHorizon: 600, Level: dev.LevelLocal, EscalationTTL: DefaultEscalationTTL}
	if err := decode(raw, &p); err != nil {
		return nil, err
	}
	if p.ThresholdOff >= p.ThresholdOn || p.Tau <= 0 || len(p.Weights) == 0 {
		return nil, errors.New("need threshold_off < threshold_on, tau > 0, weights")
	}
	g := &Integrator{id: id, p: p, ids: idgen{Prefix: id}}
	g.State = integratorState{Act: map[string]float64{}, T: map[string]float64{},
		Disarmed: map[string]bool{}, LastFire: map[string]float64{},
		Seen: map[string][]float64{}, Triggers: map[string][]string{},
		Sens: map[string]string{}}
	return g, nil
}

func (g *Integrator) Manifest() dev.Manifest {
	subs := make([]string, 0, len(g.p.Weights))
	for t := range g.p.Weights {
		subs = append(subs, t)
	}
	sort.Strings(subs)
	return dev.Manifest{Kind: "integrator", Version: "1.1.0", Subscribes: subs,
		Emits: []string{"escalation"}, SafetyClass: dev.Advise, Stateful: true,
		Params: map[string]any{"weights": g.p.Weights, "tau": g.p.Tau,
			"threshold_on": g.p.ThresholdOn, "threshold_off": g.p.ThresholdOff,
			"cooldown": g.p.Cooldown, "novelty_horizon": g.p.NoveltyHorizon,
			"level": g.p.Level}}
}

func (g *Integrator) score(ev dev.Event) float64 {
	w := g.p.Weights[ev.Type]
	if w == 0 {
		return 0
	}
	now, k := ev.Arrival(), ev.Key()
	q := g.State.Seen[k]
	i := 0
	for i < len(q) && now-q[i] > g.p.NoveltyHorizon {
		i++
	}
	q = q[i:]
	novelty := 1 / (1 + float64(len(q)))
	g.State.Seen[k] = append(q, now)
	return w * ev.Magnitude * ev.Confidence * novelty
}

func (g *Integrator) Handle(ev dev.Event) []dev.Event {
	now, e := ev.Arrival(), ev.Entity
	prior := g.State.Act[e]
	if t, ok := g.State.T[e]; ok {
		prior *= math.Exp(-(now - t) / g.p.Tau)
	}
	// Re-arm from the decayed prior activation before adding new input
	// (same fix as noogenesis/salience.py), so a strong event after a
	// quiet period is not swallowed.
	if g.State.Disarmed[e] && prior < g.p.ThresholdOff {
		delete(g.State.Disarmed, e)
	}
	a := math.Max(0, prior+g.score(ev))
	g.State.Act[e], g.State.T[e] = a, now
	tr := append(g.State.Triggers[e], ev.ID)
	if len(tr) > 8 {
		tr = tr[len(tr)-8:]
	}
	g.State.Triggers[e] = tr
	g.State.Sens[e] = dev.MostRestrictive(g.State.Sens[e], ev.Sensitivity)
	g.handled++
	if g.handled%pruneEvery == 0 {
		g.prune(now)
	}

	if g.State.Disarmed[e] || a < g.p.ThresholdOn {
		return nil
	}
	if last, ok := g.State.LastFire[e]; ok && now-last < g.p.Cooldown {
		return nil
	}
	// Hysteresis: activation is kept; the entity stays disarmed until it
	// decays below threshold_off.
	g.State.LastFire[e] = now
	g.State.Disarmed[e] = true
	sens := g.State.Sens[e]
	g.State.Triggers[e] = nil
	delete(g.State.Sens, e)
	return withTTL([]dev.Event{dev.NewEscalation(g.ids.next(), g.id, e, now, a,
		g.p.Level, "salience", sens, tr)}, g.p.EscalationTTL)
}

// prune bounds state for high-cardinality entities and keys: novelty
// history older than the horizon, and entities whose activation has
// decayed to nothing with no pending hysteresis or cooldown.
func (g *Integrator) prune(now float64) {
	for k, q := range g.State.Seen {
		if len(q) == 0 || now-q[len(q)-1] > g.p.NoveltyHorizon {
			delete(g.State.Seen, k)
		}
	}
	for e, t := range g.State.T {
		decayed := g.State.Act[e] * math.Exp(-(now-t)/g.p.Tau)
		lf, fired := g.State.LastFire[e]
		if decayed < 1e-6 && (!fired || now-lf >= g.p.Cooldown) {
			delete(g.State.Act, e)
			delete(g.State.T, e)
			delete(g.State.Disarmed, e)
			delete(g.State.LastFire, e)
			delete(g.State.Triggers, e)
			delete(g.State.Sens, e)
		}
	}
}

// StateSize reports retained per-key and per-entity entries (for tests and
// health reporting).
func (g *Integrator) StateSize() (keys, entities int) {
	return len(g.State.Seen), len(g.State.T)
}

func (g *Integrator) Tick(float64) []dev.Event { return nil }

func (g *Integrator) Snapshot() ([]byte, error) {
	g.State.N = g.ids.N
	return json.Marshal(g.State)
}

func (g *Integrator) Restore(b []byte) error {
	var s integratorState
	if err := json.Unmarshal(b, &s); err != nil {
		return err
	}
	fresh, _ := newIntegrator(g.id, nil)
	base := fresh.(*Integrator).State
	if s.Act == nil {
		s.Act = base.Act
	}
	if s.T == nil {
		s.T = base.T
	}
	if s.Disarmed == nil {
		s.Disarmed = base.Disarmed
	}
	if s.LastFire == nil {
		s.LastFire = base.LastFire
	}
	if s.Seen == nil {
		s.Seen = base.Seen
	}
	if s.Triggers == nil {
		s.Triggers = base.Triggers
	}
	if s.Sens == nil {
		s.Sens = base.Sens
	}
	g.State, g.ids.N = s, s.N
	return nil
}
