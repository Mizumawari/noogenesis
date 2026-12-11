// Package persist stores restartable host state as numbered generations.
//
// A generation is one directory holding every stateful device's snapshot
// plus a manifest with the input cursor, the device registry (kind,
// version, config hash) and the set of retired device ids. A generation is
// committed only when a record naming it and the SHA-256 of its manifest is
// appended (and fsynced) to the COMMITS log. The log is the single source
// of truth: Load only ever considers committed generations, newest first,
// verifies every checksum, falls back along the committed history if the
// newest is damaged, and fails closed if none verifies or if the log
// itself is unreadable. Uncommitted generation directories (a crash
// between writing and committing) are never selected.
//
// One writer per directory is enforced with a local lock (see Lock).
// Durability relies on fsync of files and directories; errors are
// returned, but power-loss behaviour ultimately depends on the filesystem.
package persist

import (
	"bufio"
	"bytes"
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
const Format = 2

// Cursor records how far the host has consumed its input.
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
	OutboxSeq  int64          `json:"outbox_seq"`
}

// Loaded is a verified, committed generation.
type Loaded struct {
	Manifest Manifest
	States   map[string][]byte
	FellBack bool     // the newest committed generation was unusable
	Problems []string // what was wrong with skipped generations or the log
}

type commitRecord struct {
	Generation     int64  `json:"generation"`
	ManifestSHA256 string `json:"manifest_sha256"`
	Previous       int64  `json:"previous"`
}

const commitLog = "COMMITS"

var genPattern = regexp.MustCompile(`^gen-(\d{10})$`)

func genName(n int64) string { return fmt.Sprintf("gen-%010d", n) }

var idPattern = regexp.MustCompile(`^[A-Za-z0-9._-]{1,128}$`)

// ErrNoState means the directory has never been written to.
var ErrNoState = errors.New("no committed state")

// Init prepares a state directory: it creates the (empty) COMMITS log if
// it does not exist. A directory initialised this way with generation
// directories but no commit records is a crash during the first commit and
// holds no committed state; generation directories without any log are
// not ours and make Load fail closed.
func Init(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	path := filepath.Join(dir, commitLog)
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if errors.Is(err, os.ErrExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return syncDir(dir)
}

// Commit writes a generation, commits it, and prunes old generations.
// keep is how many committed generations to retain (minimum 2).
func Commit(dir string, m Manifest, states map[string][]byte, keep int) error {
	sum, err := WriteGeneration(dir, &m, states)
	if err != nil {
		return err
	}
	if err := AppendCommit(dir, m, sum); err != nil {
		return err
	}
	return Prune(dir, keep)
}

// WriteGeneration writes generation m.Generation (not yet committed) and
// returns the manifest checksum to commit. Exposed so hosts and tests can
// observe the stages of a commit.
func WriteGeneration(dir string, m *Manifest, states map[string][]byte) (string, error) {
	if m.Generation <= 0 {
		return "", errors.New("generation must be positive")
	}
	if err := Init(dir); err != nil {
		return "", err
	}
	m.Format = Format
	tmp, err := os.MkdirTemp(dir, ".incoming-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(tmp) // no-op after rename
	for i := range m.Devices {
		d := &m.Devices[i]
		if !idPattern.MatchString(d.ID) || d.ID == "." || d.ID == ".." {
			return "", fmt.Errorf("unsafe device id %q", d.ID)
		}
		data, ok := states[d.ID]
		if !ok {
			d.File, d.SHA256 = "", ""
			continue
		}
		d.File = d.ID + ".state"
		s := sha256.Sum256(data)
		d.SHA256 = hex.EncodeToString(s[:])
		if err := writeSynced(filepath.Join(tmp, d.File), data); err != nil {
			return "", err
		}
	}
	sort.Strings(m.Retired)
	mb, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return "", err
	}
	if err := writeSynced(filepath.Join(tmp, "manifest.json"), mb); err != nil {
		return "", err
	}
	if err := syncDir(tmp); err != nil {
		return "", err
	}
	final := filepath.Join(dir, genName(m.Generation))
	if _, err := os.Lstat(final); err == nil {
		return "", fmt.Errorf("generation %d already exists", m.Generation)
	}
	if err := os.Rename(tmp, final); err != nil {
		return "", err
	}
	if err := syncDir(dir); err != nil {
		return "", err
	}
	s := sha256.Sum256(mb)
	return hex.EncodeToString(s[:]), nil
}

// AppendCommit makes a written generation committed.
func AppendCommit(dir string, m Manifest, manifestSHA string) error {
	path := filepath.Join(dir, commitLog)
	if fi, err := os.Lstat(path); err == nil && fi.Mode()&os.ModeSymlink != 0 {
		return errors.New("COMMITS is a symlink")
	}
	_, statErr := os.Stat(path)
	if err := repairTail(path); err != nil {
		return err
	}
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	b, err := json.Marshal(commitRecord{Generation: m.Generation, ManifestSHA256: manifestSHA,
		Previous: m.Previous})
	if err != nil {
		f.Close()
		return err
	}
	if _, err := f.Write(append(b, '\n')); err != nil {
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
	if errors.Is(statErr, os.ErrNotExist) {
		return syncDir(dir)
	}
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

func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// repairTail truncates an incomplete final line (a write interrupted by a
// crash) and moves its bytes to <path>.quarantine, so the next append
// starts on a clean line. Callers must hold the writer lock.
func repairTail(path string) error {
	b, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) || len(b) == 0 {
		return nil
	}
	if err != nil {
		return err
	}
	if b[len(b)-1] == '\n' {
		return nil
	}
	cut := bytes.LastIndexByte(b, '\n') + 1
	q, err := os.OpenFile(path+".quarantine", os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	if _, err := q.Write(append(append([]byte{}, b[cut:]...), '\n')); err != nil {
		q.Close()
		return err
	}
	if err := q.Sync(); err != nil {
		q.Close()
		return err
	}
	q.Close()
	if err := os.Truncate(path, int64(cut)); err != nil {
		return err
	}
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Sync()
}

// readLines parses a JSON Lines file. An incomplete final line (no
// trailing newline) is reported as torn and skipped; any other line that
// does not parse is an error.
func readLines(path string, each func(line int, b []byte) error) (torn bool, err error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return false, err
	}
	torn = len(b) > 0 && b[len(b)-1] != '\n'
	sc := bufio.NewScanner(bytes.NewReader(b))
	sc.Buffer(make([]byte, 1<<20), 1<<26)
	n, total := 0, bytes.Count(b, []byte{'\n'})
	for sc.Scan() {
		n++
		if torn && n > total {
			break // the incomplete tail
		}
		if len(bytes.TrimSpace(sc.Bytes())) == 0 {
			continue
		}
		if err := each(n, sc.Bytes()); err != nil {
			return torn, fmt.Errorf("%s line %d: %w", filepath.Base(path), n, err)
		}
	}
	return torn, sc.Err()
}

func readCommits(dir string) ([]commitRecord, bool, error) {
	var recs []commitRecord
	torn, err := readLines(filepath.Join(dir, commitLog), func(_ int, b []byte) error {
		var r commitRecord
		if err := json.Unmarshal(b, &r); err != nil {
			return err
		}
		if r.Generation <= 0 || len(r.ManifestSHA256) != 64 {
			return errors.New("invalid commit record")
		}
		recs = append(recs, r)
		return nil
	})
	return recs, torn, err
}

// dirGenerations lists generation directories on disk, newest first.
func dirGenerations(dir string) []int64 {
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

// Prune keeps the newest keep committed generations and removes older
// committed ones and uncommitted leftovers older than the newest commit.
func Prune(dir string, keep int) error {
	if keep < 2 {
		keep = 2
	}
	recs, _, err := readCommits(dir)
	if err != nil {
		return err
	}
	if len(recs) == 0 {
		return nil
	}
	newest := recs[len(recs)-1].Generation
	committed := map[int64]bool{}
	for _, r := range recs {
		committed[r.Generation] = true
	}
	kept := 0
	for _, g := range dirGenerations(dir) {
		switch {
		case !committed[g] && g < newest:
			_ = os.RemoveAll(filepath.Join(dir, genName(g)))
		case committed[g]:
			kept++
			if kept > keep {
				_ = os.RemoveAll(filepath.Join(dir, genName(g)))
			}
		}
	}
	return nil
}

// NextGeneration returns a number higher than any generation on disk or in
// the log, so damaged or uncommitted ones are never overwritten.
func NextGeneration(dir string) int64 {
	var max int64
	if g := dirGenerations(dir); len(g) > 0 {
		max = g[0]
	}
	if recs, _, err := readCommits(dir); err == nil {
		for _, r := range recs {
			if r.Generation > max {
				max = r.Generation
			}
		}
	}
	return max + 1
}

// Load returns the newest committed generation that verifies.
func Load(dir string) (*Loaded, error) {
	path := filepath.Join(dir, commitLog)
	fi, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		if len(dirGenerations(dir)) > 0 {
			return nil, errors.New("generation directories exist but the COMMITS log is missing (failing closed)")
		}
		return nil, ErrNoState
	}
	if err != nil {
		return nil, err
	}
	if fi.Mode()&os.ModeSymlink != 0 {
		return nil, errors.New("COMMITS is a symlink (failing closed)")
	}
	recs, torn, err := readCommits(dir)
	if err != nil {
		return nil, fmt.Errorf("commit log unreadable (failing closed): %w", err)
	}
	var problems []string
	if torn {
		problems = append(problems, "incomplete final commit record ignored (not committed)")
	}
	if len(recs) == 0 {
		return nil, ErrNoState // initialised; nothing committed yet (any generation dirs are uncommitted)
	}
	skipped := 0
	for i := len(recs) - 1; i >= 0; i-- {
		r := recs[i]
		l, err := loadGen(dir, r)
		if err != nil {
			problems = append(problems, fmt.Sprintf("generation %d: %v", r.Generation, err))
			skipped++
			continue
		}
		l.FellBack = skipped > 0
		l.Problems = problems
		return l, nil
	}
	return nil, fmt.Errorf("no committed generation verifies (failing closed): %s", strings.Join(problems, "; "))
}

func loadGen(dir string, r commitRecord) (*Loaded, error) {
	gdir := filepath.Join(dir, genName(r.Generation))
	if fi, err := os.Lstat(gdir); err != nil {
		return nil, fmt.Errorf("directory missing: %w", err)
	} else if !fi.IsDir() {
		return nil, errors.New("not a directory")
	}
	mb, err := os.ReadFile(filepath.Join(gdir, "manifest.json"))
	if err != nil {
		return nil, err
	}
	s := sha256.Sum256(mb)
	if hex.EncodeToString(s[:]) != r.ManifestSHA256 {
		return nil, errors.New("manifest checksum does not match the commit record")
	}
	var m Manifest
	if err := json.Unmarshal(mb, &m); err != nil {
		return nil, fmt.Errorf("manifest: %w", err)
	}
	if m.Format != Format {
		return nil, fmt.Errorf("unsupported manifest format %d", m.Format)
	}
	if m.Generation != r.Generation {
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
