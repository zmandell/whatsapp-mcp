package main

import (
	"database/sql"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/types/events"

	waProto "go.mau.fi/whatsmeow/binary/proto"
	"google.golang.org/protobuf/proto"
)

func TestExtractTextContentIncludesCaptions(t *testing.T) {
	cases := map[string]*waProto.Message{
		"plain":    {Conversation: proto.String("plain")},
		"extended": {ExtendedTextMessage: &waProto.ExtendedTextMessage{Text: proto.String("extended")}},
		"photo":    {ImageMessage: &waProto.ImageMessage{Caption: proto.String("photo")}},
		"clip":     {VideoMessage: &waProto.VideoMessage{Caption: proto.String("clip")}},
		"invoice":  {DocumentMessage: &waProto.DocumentMessage{Caption: proto.String("invoice")}},
	}
	for want, msg := range cases {
		if got := extractTextContent(msg); got != want {
			t.Errorf("extractTextContent = %q, want %q", got, want)
		}
	}
	if got := extractTextContent(&waProto.Message{ImageMessage: &waProto.ImageMessage{}}); got != "" {
		t.Errorf("photo without caption should have no text, got %q", got)
	}
}

func TestExtractReplyToID(t *testing.T) {
	quoting := &waProto.ContextInfo{StanzaID: proto.String("PDF123")}
	cases := []*waProto.Message{
		{ExtendedTextMessage: &waProto.ExtendedTextMessage{Text: proto.String("see this"), ContextInfo: quoting}},
		{ImageMessage: &waProto.ImageMessage{ContextInfo: quoting}},
		{DocumentMessage: &waProto.DocumentMessage{ContextInfo: quoting}},
		{AudioMessage: &waProto.AudioMessage{ContextInfo: quoting}},
	}
	for i, msg := range cases {
		if got := extractReplyToID(msg); got != "PDF123" {
			t.Errorf("case %d: extractReplyToID = %q, want PDF123", i, got)
		}
	}
	for i, msg := range []*waProto.Message{
		nil,
		{Conversation: proto.String("not a reply")},
		{ExtendedTextMessage: &waProto.ExtendedTextMessage{Text: proto.String("no context")}},
	} {
		if got := extractReplyToID(msg); got != "" {
			t.Errorf("non-reply %d: got %q", i, got)
		}
	}
}

func TestUnwrapMessageFindsCaptionedDocument(t *testing.T) {
	// History sync delivers a PDF sent with a caption still wrapped like this.
	raw := &waProto.Message{DocumentWithCaptionMessage: &waProto.FutureProofMessage{
		Message: &waProto.Message{DocumentMessage: &waProto.DocumentMessage{
			FileName:    proto.String("invoice.pdf"),
			Caption:     proto.String("here's the invoice"),
			ContextInfo: &waProto.ContextInfo{StanzaID: proto.String("Q1")},
		}},
	}}
	if mediaType, _, _, _, _, _, _ := extractMediaInfo(raw); mediaType != "" {
		t.Fatalf("precondition: the wrapped form should not look like media, got %q", mediaType)
	}

	inner := unwrapMessage(raw)
	mediaType, filename, _, _, _, _, _ := extractMediaInfo(inner)
	if mediaType != "document" || filename != "invoice.pdf" {
		t.Fatalf("unwrapped media = %q %q, want document invoice.pdf", mediaType, filename)
	}
	if got := extractTextContent(inner); got != "here's the invoice" {
		t.Fatalf("caption = %q", got)
	}
	if got := extractReplyToID(inner); got != "Q1" {
		t.Fatalf("reply_to = %q", got)
	}
	if unwrapMessage(nil) != nil {
		t.Fatal("unwrapMessage(nil) should be nil")
	}
}

func TestNewMessageStoreAddsReplyColumnToExistingDB(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("store", 0755); err != nil {
		t.Fatal(err)
	}
	// A database created by an earlier release, without reply_to_id.
	old, err := sql.Open("sqlite3", "file:store/messages.db")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := old.Exec(`CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
		CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP,
			is_from_me BOOLEAN, media_type TEXT, filename TEXT, url TEXT, media_key BLOB, file_sha256 BLOB,
			file_enc_sha256 BLOB, file_length INTEGER, PRIMARY KEY (id, chat_jid));
		INSERT INTO chats (jid) VALUES ('c@s.whatsapp.net');
		INSERT INTO messages (id, chat_jid, content) VALUES ('old', 'c@s.whatsapp.net', 'kept');`); err != nil {
		t.Fatal(err)
	}
	old.Close()

	// Opening twice proves the migration is safe to re-run on every start.
	for i := 0; i < 2; i++ {
		s, err := NewMessageStore()
		if err != nil {
			t.Fatalf("open %d: %v", i, err)
		}
		s.Close()
	}

	s, err := NewMessageStore()
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	now := time.Date(2026, 12, 11, 9, 0, 0, 0, time.UTC)
	if err := s.StoreMessage("pdf", "c@s.whatsapp.net", "bob", "", now, false,
		"document", "invoice.pdf", "", nil, nil, nil, 10, ""); err != nil {
		t.Fatal(err)
	}
	if err := s.StoreMessage("reply", "c@s.whatsapp.net", "me", "looks good", now.Add(time.Minute), true,
		"", "", "", nil, nil, nil, 0, "pdf"); err != nil {
		t.Fatal(err)
	}

	var content string
	var replyTo, pdfReplyTo sql.NullString
	if err := s.db.QueryRow(`SELECT content FROM messages WHERE id = 'old'`).Scan(&content); err != nil || content != "kept" {
		t.Fatalf("existing row lost: %q %v", content, err)
	}
	if err := s.db.QueryRow(`SELECT reply_to_id FROM messages WHERE id = 'reply'`).Scan(&replyTo); err != nil || replyTo.String != "pdf" {
		t.Fatalf("reply_to_id = %v %v", replyTo, err)
	}
	if err := s.db.QueryRow(`SELECT reply_to_id FROM messages WHERE id = 'pdf'`).Scan(&pdfReplyTo); err != nil || pdfReplyTo.Valid {
		t.Fatalf("a non-reply should store NULL, got %v %v", pdfReplyTo, err)
	}
}

func TestExtractDirectPathKeepsSignedQuery(t *testing.T) {
	url := "https://mmg.whatsapp.net/v/t62.7118-24/13812002_698_n.enc?ccb=11-4&oh=01_SIG&oe=693A1B2C&_nc_sid=5e03e0&mms3=true"
	want := "/v/t62.7118-24/13812002_698_n.enc?ccb=11-4&oh=01_SIG&oe=693A1B2C&_nc_sid=5e03e0&mms3=true"
	if got := extractDirectPathFromURL(url); got != want {
		t.Fatalf("direct path = %q, want %q", got, want)
	}
}

func TestDownloadMediaKeepsSameNamedFilesApart(t *testing.T) {
	t.Chdir(t.TempDir())
	s, err := NewMessageStore()
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	chat := "123@s.whatsapp.net"
	now := time.Date(2026, 12, 11, 17, 49, 40, 0, time.UTC)
	if err := s.StoreChat(chat, "Maria", now); err != nil {
		t.Fatal(err)
	}
	// Two photos that arrived in the same second share a generated file name.
	for _, id := range []string{"A", "B"} {
		if err := s.StoreMessage(id, chat, "123", "", now, false, "image", "image_20261211_174940.jpg",
			"", nil, nil, nil, 0, ""); err != nil {
			t.Fatal(err)
		}
	}
	dirA := "store/123@s.whatsapp.net/A"
	if err := os.MkdirAll(dirA, 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dirA+"/image_20261211_174940.jpg", []byte("photo A"), 0644); err != nil {
		t.Fatal(err)
	}

	ok, _, _, pathA, err := downloadMedia(nil, s, "A", chat)
	if !ok || err != nil {
		t.Fatalf("A should be served from its cached file: %v %v", ok, err)
	}
	if data, _ := os.ReadFile(pathA); string(data) != "photo A" {
		t.Fatalf("A returned %q", data)
	}
	// B has no file yet, so it must not be handed A's photo.
	ok, _, _, pathB, err := downloadMedia(nil, s, "B", chat)
	if ok || pathB != "" {
		t.Fatalf("B must not reuse A's file, got ok=%v path=%q", ok, pathB)
	}
	if err == nil || !strings.Contains(err.Error(), "incomplete media information") {
		t.Fatalf("unexpected error for B: %v", err)
	}
}

func TestSafePathPart(t *testing.T) {
	if got := safePathPart("../../etc/passwd"); strings.Contains(got, "/") || strings.Contains(got, "..") {
		t.Fatalf("path part not sanitized: %q", got)
	}
	if got := safePathPart("3A7B0F1278B373FAD213"); got != "3A7B0F1278B373FAD213" {
		t.Fatalf("plain ID changed: %q", got)
	}
}

func TestIsExpiredMediaError(t *testing.T) {
	for _, err := range []error{whatsmeow.ErrMediaDownloadFailedWith403, whatsmeow.ErrMediaDownloadFailedWith404,
		whatsmeow.ErrMediaDownloadFailedWith410, fmt.Errorf("wrapped: %w", whatsmeow.ErrMediaDownloadFailedWith404)} {
		if !isExpiredMediaError(err) {
			t.Errorf("%v should trigger a re-upload", err)
		}
	}
	for _, err := range []error{nil, whatsmeow.ErrInvalidMediaHMAC, fmt.Errorf("network down")} {
		if isExpiredMediaError(err) {
			t.Errorf("%v should not trigger a re-upload", err)
		}
	}
}

func TestDeliverMediaRetryReachesOnlyItsWaiter(t *testing.T) {
	mine, other := make(chan *events.MediaRetry, 1), make(chan *events.MediaRetry, 1)
	mediaRetryWaiters.Store("MINE", mine)
	mediaRetryWaiters.Store("OTHER", other)
	defer mediaRetryWaiters.Delete("MINE")
	defer mediaRetryWaiters.Delete("OTHER")

	deliverMediaRetry(&events.MediaRetry{MessageID: "MINE"})
	deliverMediaRetry(&events.MediaRetry{MessageID: "NOBODY"}) // no waiter: dropped, no panic
	deliverMediaRetry(&events.MediaRetry{MessageID: "MINE"})   // full channel: dropped, no block

	if got := (<-mine).MessageID; got != "MINE" {
		t.Fatalf("waiter got %q", got)
	}
	select {
	case evt := <-other:
		t.Fatalf("another download received %q", evt.MessageID)
	default:
	}
}

func TestRequestMediaReuploadFailsCleanlyWithoutClient(t *testing.T) {
	t.Chdir(t.TempDir())
	s, err := NewMessageStore()
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	chat := "123@s.whatsapp.net"
	_ = s.StoreChat(chat, "Maria", time.Now())
	if err := s.StoreMessage("M1", chat, "123", "", time.Now(), false, "image", "x.jpg", "", nil, nil, nil, 0, ""); err != nil {
		t.Fatal(err)
	}
	if _, err := requestMediaReupload(nil, s, "M1", chat, []byte("key")); err == nil ||
		!strings.Contains(err.Error(), "re-upload request") {
		t.Fatalf("expected a send failure, got %v", err)
	}
	if _, ok := mediaRetryWaiters.Load("M1"); ok {
		t.Fatal("waiter left registered after failure")
	}
	if _, err := requestMediaReupload(nil, s, "UNKNOWN", chat, nil); err == nil || !strings.Contains(err.Error(), "not found") {
		t.Fatalf("unknown message should fail lookup, got %v", err)
	}
}
