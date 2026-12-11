package main

import (
	"encoding/json"
	"net/http"
	"sync/atomic"
	"time"

	"go.mau.fi/whatsmeow"
)

// healthGrace is how long the bridge may be disconnected before /api/health
// reports unhealthy. Brief reconnects are normal; the host restarts an
// unhealthy service, so failing on every blip would bounce it needlessly.
const healthGrace = 10 * time.Minute

// connHealth tracks when the bridge was last connected and logged in. A
// silent disconnect (e.g. WhatsApp refusing an outdated client) otherwise
// leaves the server up and serving stale data with nothing to alert on.
type connHealth struct {
	start    time.Time
	lastOK   atomic.Int64 // unix seconds of the last connected+logged-in observation
	outdated atomic.Bool  // WhatsApp refused this client version (405)
}

var bridgeHealth = newConnHealth(time.Now())

func newConnHealth(start time.Time) *connHealth {
	return &connHealth{start: start}
}

func (h *connHealth) observe(connected bool, now time.Time) {
	if connected {
		h.lastOK.Store(now.Unix())
		h.outdated.Store(false)
	}
}

func (h *connHealth) markOutdated() { h.outdated.Store(true) }

type healthStatus struct {
	OK                 bool   `json:"ok"`
	Connected          bool   `json:"connected"`
	LoggedIn           bool   `json:"logged_in"`
	DisconnectedForSec int64  `json:"disconnected_for_seconds,omitempty"`
	Reason             string `json:"reason,omitempty"`
}

func (h *connHealth) status(connected, loggedIn bool, now time.Time) healthStatus {
	s := healthStatus{OK: true, Connected: connected, LoggedIn: loggedIn}
	if connected && loggedIn {
		return s
	}
	// Measure from the last good moment, or from startup if there was none,
	// so a fresh start gets the same grace period to connect.
	since := h.start
	if last := h.lastOK.Load(); last > 0 && time.Unix(last, 0).After(since) {
		since = time.Unix(last, 0)
	}
	down := now.Sub(since)
	s.DisconnectedForSec = int64(down / time.Second)
	switch {
	case !loggedIn:
		s.Reason = "logged out of WhatsApp: re-pair the bridge by scanning the QR code"
	case h.outdated.Load():
		s.Reason = "WhatsApp rejected this client version (405): update whatsmeow and redeploy"
	default:
		s.Reason = "not connected to WhatsApp"
	}
	s.OK = down < healthGrace
	return s
}

// healthHandler reports connection state: 200 while connected (or within the
// grace period), 503 after that. Deliberately unauthenticated so the
// platform's health check can call it; it reveals only connection state.
func healthHandler(client *whatsmeow.Client, h *connHealth) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		connected := client.IsConnected()
		loggedIn := client.IsLoggedIn()
		h.observe(connected && loggedIn, time.Now())
		s := h.status(connected, loggedIn, time.Now())
		w.Header().Set("Content-Type", "application/json")
		if !s.OK {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		json.NewEncoder(w).Encode(s)
	}
}

// watchConnection records connection state even when nobody calls the health
// endpoint, so the disconnected-for time is measured from the real drop.
func watchConnection(client *whatsmeow.Client, h *connHealth) {
	ticker := time.NewTicker(15 * time.Second)
	defer ticker.Stop()
	for range ticker.C {
		h.observe(client.IsConnected() && client.IsLoggedIn(), time.Now())
	}
}
