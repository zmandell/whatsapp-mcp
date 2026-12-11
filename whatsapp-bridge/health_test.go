package main

import (
	"strings"
	"testing"
	"time"
)

func TestHealthConnectedIsOK(t *testing.T) {
	start := time.Date(2026, 12, 11, 18, 0, 0, 0, time.UTC)
	h := newConnHealth(start)
	s := h.status(true, true, start.Add(time.Hour))
	if !s.OK || s.Reason != "" {
		t.Fatalf("connected should be healthy: %+v", s)
	}
}

func TestHealthStartupGrace(t *testing.T) {
	start := time.Date(2026, 12, 11, 18, 0, 0, 0, time.UTC)
	h := newConnHealth(start)
	if s := h.status(false, true, start.Add(9*time.Minute)); !s.OK {
		t.Fatalf("still within the startup grace period: %+v", s)
	}
	if s := h.status(false, true, start.Add(11*time.Minute)); s.OK {
		t.Fatalf("never connected after 11 minutes should be unhealthy: %+v", s)
	}
}

func TestHealthMeasuresFromLastConnection(t *testing.T) {
	start := time.Date(2026, 12, 11, 18, 0, 0, 0, time.UTC)
	h := newConnHealth(start)
	h.observe(true, start.Add(time.Hour)) // connected for a while, then dropped
	if s := h.status(false, true, start.Add(time.Hour+5*time.Minute)); !s.OK || s.DisconnectedForSec != 300 {
		t.Fatalf("a 5 minute drop is within grace: %+v", s)
	}
	s := h.status(false, true, start.Add(time.Hour+12*time.Minute))
	if s.OK || s.Reason != "not connected to WhatsApp" {
		t.Fatalf("a 12 minute drop should fail: %+v", s)
	}
}

func TestHealthReasons(t *testing.T) {
	start := time.Date(2026, 12, 11, 18, 0, 0, 0, time.UTC)
	later := start.Add(time.Hour)

	h := newConnHealth(start)
	h.markOutdated()
	if s := h.status(false, true, later); s.OK || !strings.Contains(s.Reason, "405") {
		t.Fatalf("outdated client should say so: %+v", s)
	}
	h.observe(true, later) // reconnecting after an update clears it
	if s := h.status(false, true, later.Add(time.Minute)); strings.Contains(s.Reason, "405") {
		t.Fatalf("405 reason should clear after reconnecting: %+v", s)
	}

	h2 := newConnHealth(start)
	if s := h2.status(true, false, later); s.OK || !strings.Contains(s.Reason, "QR") {
		t.Fatalf("logged out should ask to re-pair: %+v", s)
	}
}
