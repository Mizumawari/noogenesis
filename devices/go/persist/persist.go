// Package persist stores restartable host state as numbered generations.
//
// A generation is one directory holding every stateful device's snapshot
// plus a manifest with the input cursor, the device registry (kind,
// version, config hash) and the set of retired device ids. A generation
// becomes current only when the CURRENT pointer file is atomically
// replaced, so device state and cursor always move together: a crash at
// any point leaves the previous generation intact.
//
// Load verifies every file's SHA-256 and falls back to the previous good
// generation if the newest is damaged; if no generation verifies it fails
// closed. Nothing here talks to the network or a model.
package persist

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// Format is the manifest format version.
const Format = 1

// Cursor records how far the host has consumed its input. Restoring a
// generation and resuming the input after Cursor reproduces the run
// (at-least-once for anything emitted after the last commit).
type Cursor struct {
	Events       int64   `json:"events"`         // input events consumed
	LastID       string  `json:"last_id"`        // id of the last consumed event
	LastSource   string  `json:"last_source"`    // its source
	LastArrival  float64 `json:"last_arrival"`   // its arrival time
	NextTick     float64 `json:"next_tick"`      // next tick on the event clock
	TicksStarted bool    `json:"ticks_started"`  // whether the tick grid is set
	WallLastTick float64 `json:"wall_last_tick"` // live mode: Unix time of last tick
}

// DeviceRecord describes one device in a generation.
type DeviceRecord struct {
	ID         string `json:"id"`
	Kind       string `json:"kind"`
	Version    string `json:"version"`
	ConfigHash string `json:"config_hash"`
	State      string `json:"state"`          // enabled | disabled
	File       string `json:"file,omitempty"` // snapshot file in the generation
	SHA256     string `json:"sha256,omitempty"`
}

// Manifest is the content of a generation.
type Manifest struct {
	Format     int            `json:"format"`
	Generation int64          `json:"generation"`
	Previous   int64          `json:"previous"` // 0 if none
	CreatedAt  float64        `json:"created_at"`
	Cursor     Cursor         `json:"cursor"`
	Devices    []DeviceRecord `json:"devices"`
	Retired    []string       `json:"retired"`
	Restarts   int64          `json:"restarts"`
	OutboxSeq  int64          `json:"outbox_seq"` // outbox entries committed with this generation
}

// Loaded is a verified generation.
type Loaded struct {
	Manifest Manifest
	States   map[string][]byte
	FellBack bool     // the newest generation was unusable
	Problems []string // what was wrong with skipped generations
}

const current = "CURRENT"

var genPattern = regexp.MustCompile(`^gen-(\d{10})$`)

func genName(n int64) string { return fmt.Sprintf("gen-%010d", n) }

var idPattern = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// Commit writes states as generation m.Generation and makes it current.
// m.Devices must list every device; File/SHA256 are filled in here.
// keep is how many generations to retain (minimum 2).
func Commit(dir string, m Manifest, states map[string][]byte, keep int) error {
	if err := writeGeneration(dir, &m, states); err != nil {
		return err
	}
	if err := flip(dir, m.Generation); err != nil {
		return err
	}
	prune(dir, keep)
	return nil
}

func writeGeneration(dir string, m *Manifest, states map[string][]byte) error {
	if m.Generation <= 0 {
		return errors.New("generation must be positive")
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	m.Format = Format
	tmp, err := os.MkdirTemp(dir, ".incoming-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp) // no-op after rename
	for i := range m.Devices {
		d := &m.Devices[i]
		if !idPattern.MatchString(d.ID) || d.ID == "." || d.ID == ".." {
			return fmt.Errorf("unsafe device id %q", d.ID)
		}
		data, ok := states[d.ID]
		if !ok {
			d.File, d.SHA256 = "", ""
			continue
		}
		d.File = d.ID + ".state"
		sum := sha256.Sum256(data)
		d.SHA256 = hex.EncodeToString(sum[:])
		if err := writeSynced(filepath.Join(tmp, d.File), data); err != nil {
			return err
		}
	}
	sort.Strings(m.Retired)
	mb, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return err
	}
	if err := writeSynced(filepath.Join(tmp, "manifest.json"), mb); err != nil {
		return err
	}
	syncDir(tmp)
	final := filepath.Join(dir, genName(m.Generation))
	if _, err := os.Lstat(final); err == nil {
		return fmt.Errorf("generation %d already exists", m.Generation)
	}
	if err := os.Rename(tmp, final); err != nil {
		return err
	}
	syncDir(dir)
	return nil
}

func flip(dir string, gen int64) error {
	if err := writeSyncedAtomic(dir, current, []byte(genName(gen)+"\n")); err != nil {
		return err
	}
	syncDir(dir)
	return nil
}

func writeSynced(path string, data []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

func writeSyncedAtomic(dir, name string, data []byte) error {
	target := filepath.Join(dir, name)
	if fi, err := os.Lstat(target); err == nil && fi.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("refusing to overwrite symlink %s", target)
	}
	f, err := os.CreateTemp(dir, "."+name+".*.tmp")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer os.Remove(tmp)
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, target)
}

func syncDir(dir string) {
	if d, err := os.Open(dir); err == nil {
		_ = d.Sync()
		d.Close()
	}
}

// generations lists existing generation numbers, newest first.
func generations(dir string) []int64 {
	ents, _ := os.ReadDir(dir)
	var out []int64
	for _, e := range ents {
		if m := genPattern.FindStringSubmatch(e.Name()); m != nil && e.IsDir() {
			n, _ := strconv.ParseInt(m[1], 10, 64)
			out = append(out, n)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i] > out[j] })
	return out
}

func prune(dir string, keep int) {
	if keep < 2 {
		keep = 2
	}
	cur, _ := currentGen(dir)
	gens := generations(dir)
	kept := 0
	for _, g := range gens {
		if g > cur { // written but never made current: leave for inspection
			continue
		}
		kept++
		if kept > keep {
			_ = os.RemoveAll(filepath.Join(dir, genName(g)))
		}
	}
}

func currentGen(dir string) (int64, error) {
	path := filepath.Join(dir, current)
	fi, err := os.Lstat(path)
	if err != nil {
		return 0, err
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return 0, errors.New("CURRENT is a symlink")
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	m := genPattern.FindStringSubmatch(strings.TrimSpace(string(b)))
	if m == nil {
		return 0, fmt.Errorf("CURRENT is malformed: %q", strings.TrimSpace(string(b)))
	}
	return strconv.ParseInt(m[1], 10, 64)
}

// ErrNoState means the directory has never been committed to.
var ErrNoState = errors.New("no committed state")

// Load returns the current generation, verified. If it is damaged, Load
// walks back through older committed generations and reports what it
// skipped. If none verifies, it fails closed with an error.
func Load(dir string) (*Loaded, error) {
	cur, err := currentGen(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil, ErrNoState
	}
	var problems []string
	if err != nil {
		problems = append(problems, err.Error())
		cur = 1 << 62 // CURRENT unreadable: consider every generation
	}
	for _, g := range generations(dir) {
		if g > cur {
			continue // never made current
		}
		l, err := loadGen(dir, g)
		if err != nil {
			problems = append(problems, fmt.Sprintf("generation %d: %v", g, err))
			continue
		}
		l.FellBack = len(problems) > 0
		l.Problems = problems
		return l, nil
	}
	if len(problems) == 0 {
		problems = append(problems, fmt.Sprintf("generation %d missing", cur))
	}
	return nil, fmt.Errorf("no valid generation (failing closed): %s", strings.Join(problems, "; "))
}

func loadGen(dir string, g int64) (*Loaded, error) {
	gdir := filepath.Join(dir, genName(g))
	mb, err := os.ReadFile(filepath.Join(gdir, "manifest.json"))
	if err != nil {
		return nil, err
	}
	var m Manifest
	if err := json.Unmarshal(mb, &m); err != nil {
		return nil, fmt.Errorf("manifest: %w", err)
	}
	if m.Format != Format {
		return nil, fmt.Errorf("unsupported manifest format %d", m.Format)
	}
	if m.Generation != g {
		return nil, fmt.Errorf("manifest says generation %d", m.Generation)
	}
	states := map[string][]byte{}
	for _, d := range m.Devices {
		if d.File == "" {
			continue
		}
		if d.File != d.ID+".state" || !idPattern.MatchString(d.ID) {
			return nil, fmt.Errorf("unexpected file name %q", d.File)
		}
		p := filepath.Join(gdir, d.File)
		if fi, err := os.Lstat(p); err != nil {
			return nil, err
		} else if fi.Mode()&os.ModeSymlink != 0 {
			return nil, fmt.Errorf("%s is a symlink", d.File)
		}
		data, err := os.ReadFile(p)
		if err != nil {
			return nil, err
		}
		sum := sha256.Sum256(data)
		if hex.EncodeToString(sum[:]) != d.SHA256 {
			return nil, fmt.Errorf("%s: checksum mismatch", d.File)
		}
		states[d.ID] = data
	}
	return &Loaded{Manifest: m, States: states}, nil
}

// NextGeneration returns a generation number higher than any on disk,
// including damaged or never-current ones, so they are never overwritten.
func NextGeneration(dir string) int64 {
	if g := generations(dir); len(g) > 0 {
		return g[0] + 1
	}
	return 1
}
