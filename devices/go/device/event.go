// Package device defines the device contract (docs/DEVICE-CONTRACT.md) and a
// reference runtime that runs many devices in one process.
package device

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strings"
)

// SchemaVersion matches noogenesis/events.py.
const SchemaVersion = 1

// Event is one JSON Lines record. Field names match the Python schema.
// All text fields are data, never instructions.
type Event struct {
	ID          string   `json:"id"`
	Source      string   `json:"source"`
	ObservedAt  float64  `json:"observed_at"`
	IngestedAt  *float64 `json:"ingested_at,omitempty"`
	Type        string   `json:"type"`
	Entity      string   `json:"entity"`
	Magnitude   float64  `json:"magnitude"`
	Confidence  float64  `json:"confidence"`
	EvidenceRef string   `json:"evidence_ref,omitempty"`
	TTL         *float64 `json:"ttl,omitempty"`
	DedupKey    string   `json:"dedup_key,omitempty"`
	Sensitivity string   `json:"sensitivity,omitempty"`
	Tags        []string `json:"tags,omitempty"`
	Schema      int      `json:"schema"`
}

// Arrival is the time the event became available.
func (e Event) Arrival() float64 {
	if e.IngestedAt != nil {
		return *e.IngestedAt
	}
	return e.ObservedAt
}

// Key is the deduplication key, falling back to type and entity.
func (e Event) Key() string {
	if e.DedupKey != "" {
		return e.DedupKey
	}
	return e.Type + ":" + e.Entity
}

// Validate checks the same invariants as the Python Event
// (see schema/golden/README.md).
func (e Event) Validate() error {
	for name, v := range map[string]string{"id": e.ID, "source": e.Source,
		"type": e.Type, "entity": e.Entity} {
		if v == "" {
			return fmt.Errorf("%s must be a non-empty string", name)
		}
	}
	nums := []float64{e.ObservedAt, e.Magnitude, e.Confidence}
	if e.IngestedAt != nil {
		nums = append(nums, *e.IngestedAt)
	}
	if e.TTL != nil {
		nums = append(nums, *e.TTL)
	}
	for _, f := range nums {
		if math.IsNaN(f) || math.IsInf(f, 0) {
			return errors.New("numbers must be finite")
		}
	}
	switch {
	case e.Schema != SchemaVersion:
		return fmt.Errorf("unsupported schema %d", e.Schema)
	case e.Confidence < 0 || e.Confidence > 1:
		return fmt.Errorf("confidence out of range: %v", e.Confidence)
	case e.Magnitude < 0:
		return fmt.Errorf("magnitude must be non-negative: %v", e.Magnitude)
	case e.TTL != nil && *e.TTL <= 0:
		return errors.New("ttl must be positive when given")
	}
	switch e.Sensitivity {
	case "", "public", "internal", "restricted":
	default:
		return fmt.Errorf("unknown sensitivity %q", e.Sensitivity)
	}
	return nil
}

// ParseEvent decodes and validates one JSON line with the same rules as
// the Python package (schema/golden). Omitted magnitude, confidence and
// schema default to 1 and sensitivity to "public"; required fields must be
// present; unknown fields are ignored.
func ParseEvent(line []byte) (Event, error) {
	raw := map[string]json.RawMessage{}
	if err := json.Unmarshal(line, &raw); err != nil {
		return Event{}, fmt.Errorf("event must be a JSON object: %w", err)
	}
	for _, k := range []string{"id", "source", "observed_at", "type", "entity"} {
		if _, ok := raw[k]; !ok {
			return Event{}, fmt.Errorf("missing required field %q", k)
		}
	}
	var e Event
	if err := json.Unmarshal(line, &e); err != nil {
		return Event{}, err
	}
	if _, ok := raw["magnitude"]; !ok {
		e.Magnitude = 1
	}
	if _, ok := raw["confidence"]; !ok {
		e.Confidence = 1
	}
	if _, ok := raw["schema"]; !ok {
		e.Schema = SchemaVersion
	}
	if e.Sensitivity == "" {
		e.Sensitivity = "public"
	}
	return e, e.Validate()
}

// Escalation levels from the contract.
const (
	LevelLocal    = "local"
	LevelUpstream = "upstream"
)

var sensRank = map[string]int{"": 0, "public": 0, "internal": 1, "restricted": 2}

// MostRestrictive returns the most restrictive sensitivity of its inputs
// ("public" when empty). Derived events must carry it, so that a host's
// egress filter sees the classification of everything they were built from.
func MostRestrictive(levels ...string) string {
	best := "public"
	for _, l := range levels {
		if sensRank[l] > sensRank[best] {
			best = l
		}
	}
	return best
}

// NewEscalation builds an escalation event. Evidence ids are joined into
// evidence_ref; the reason goes into tags; sensitivity must be the most
// restrictive sensitivity of the evidence.
func NewEscalation(id, source, entity string, at, magnitude float64,
	level, reason, sensitivity string, evidence []string) Event {
	return Event{
		ID: id, Source: source, ObservedAt: at, Type: "escalation",
		Entity: entity, Magnitude: magnitude, Confidence: 1,
		EvidenceRef: strings.Join(evidence, ","), Sensitivity: MostRestrictive(sensitivity),
		Tags: []string{"level:" + level, "reason:" + reason}, Schema: SchemaVersion,
	}
}
