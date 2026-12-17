#include "poll_transport.hpp"
#include "scout_poll.h"
#include <algorithm>
#include <cassert>
#include <cstring>
#include <iostream>
#include <random>
#include <string>
#include <vector>

using namespace scout_poll;
static constexpr std::uint32_t SESSION = 0x12345678;
static Frame request(Kind kind, std::uint16_t sequence = 0, std::uint8_t fragment = 0) {
    Frame frame{}; frame.kind = kind; frame.session = SESSION;
    frame.sequence = sequence; frame.fragment = fragment; return frame;
}
static std::array<char, kWireBytes> wire(const Frame &frame) {
    std::array<char, kWireBytes> out{}; assert(encode(frame, out)); return out;
}
static Result send(Engine &engine, const Frame &frame, std::uint32_t now = 10) {
    auto line = wire(frame); Result r = engine.receive(line.data(), line.size(), now);
    if (r.emit) { auto bytes = wire(r.frame); assert(bytes.size() == 24); assert(!r.release_tx); }
    return r;
}
static void open(Engine &engine, std::uint32_t now = 0) {
    assert(send(engine, request(Kind::Open), now).frame.kind == Kind::Opened);
    assert(engine.active());
}
static void put16(std::uint8_t *p, std::uint16_t value) { p[0] = value & 255; p[1] = value >> 8; }
static std::vector<std::uint8_t> record(Engine &engine, std::uint16_t &sequence) {
    Result first = send(engine, request(Kind::Poll));
    assert(first.emit && first.frame.kind == Kind::Data);
    sequence = first.frame.sequence;
    std::vector<std::uint8_t> data(first.frame.payload.begin(), first.frame.payload.end());
    const std::size_t length = data[0] | (static_cast<unsigned>(data[1]) << 8);
    for (std::size_t i = 1; i * 6 < length + 6; ++i) {
        auto r = send(engine, request(Kind::Poll, sequence, static_cast<std::uint8_t>(i)));
        assert(r.emit && r.frame.kind == Kind::Data);
        data.insert(data.end(), r.frame.payload.begin(), r.frame.payload.end());
    }
    data.resize(length + 6);
    return data;
}
static Frame ack(std::uint16_t sequence, const std::vector<std::uint8_t> &data) {
    Frame a = request(Kind::Ack, sequence, static_cast<std::uint8_t>((data.size() - 1) / 6));
    put16(a.payload.data(), crc16(data.data(), data.size())); return a;
}
static std::vector<Frame> command(std::uint16_t sequence, const std::string &text) {
    std::vector<std::uint8_t> bytes(text.size() + 6);
    put16(bytes.data(), static_cast<std::uint16_t>(text.size()));
    put16(bytes.data() + 2, crc16(reinterpret_cast<const std::uint8_t *>(text.data()), text.size()));
    std::copy(text.begin(), text.end(), bytes.begin() + 6);
    std::vector<Frame> frames;
    for (std::size_t offset = 0; offset < bytes.size(); offset += 6) {
        auto frame = request(Kind::Command, sequence, static_cast<std::uint8_t>(offset / 6));
        std::copy_n(bytes.begin() + offset, std::min(std::size_t{6}, bytes.size() - offset), frame.payload.begin());
        frames.push_back(frame);
    }
    return frames;
}
static void codec_tests() {
    const std::string check = "123456789";
    assert(crc16(reinterpret_cast<const std::uint8_t *>(check.data()), check.size()) == 0x29b1);
    auto f = request(Kind::Data, 65535, 40); f.payload = {{0, 1, 127, 128, 254, 255}};
    auto line = wire(f); Frame back{}; assert(decode(line.data(), line.size(), back));
    assert(back.session == f.session && back.sequence == f.sequence && back.fragment == f.fragment && back.payload == f.payload);
    for (std::size_t i = 0; i < line.size(); ++i) {
        auto corrupt = line; corrupt[i] ^= 1; assert(!decode(corrupt.data(), corrupt.size(), back));
    }
    assert(!decode(line.data(), line.size() - 1, back));
    Receiver rx; std::array<char, kWireBytes> assembled{};
    for (std::size_t i = 0; i < line.size() - 1; ++i) assert(!rx.byte(line[i], assembled));
    assert(rx.byte('\n', assembled) && assembled == line);
    for (char c : std::string(500, 'X')) assert(!rx.byte(c, assembled));
    assert(!rx.byte('\n', assembled));
    for (char c : line) rx.byte(c, assembled);
    assert(assembled == line);
    std::cout << "golden=" << std::string(line.data(), line.size());
}
static void lifecycle_tests() {
    Engine e; assert(!send(e, request(Kind::Poll)).emit);
    Frame unknown = request(static_cast<Kind>(15)); assert(!send(e, unknown).emit);
    open(e, 100);
    auto wrong = request(Kind::Poll); wrong.session++; assert(!send(e, wrong, 120).emit);
    assert(!send(e, unknown, 150).emit);
    assert(e.tick(30099).release_tx == false);
    auto expired = e.tick(30100); assert(expired.release_tx && !expired.emit && !e.active());
    assert(!send(e, request(Kind::Open), 30101).emit); // Retired nonce cannot reopen.
    auto fresh = request(Kind::Open); fresh.session++;
    assert(send(e, fresh, 30102).emit);
    auto close = request(Kind::Close); close.session++;
    auto closed = send(e, close, 30103); assert(closed.release_tx && !closed.emit);
    Engine wrap; open(wrap, 0xfffffff0u); assert(!wrap.tick(100).release_tx);
    assert(wrap.tick(29984).release_tx);
    Engine rebooted; assert(!send(rebooted, request(Kind::Poll, 1)).emit);
    assert(!send(rebooted, request(Kind::Ack, 1)).emit);
}
static void records_tests() {
    Engine e; open(e);
    const std::string value = "@W,1,100,00:00:00:00:00:00,-70,36,5180,3,4,4,0,4142*00\n";
    assert(e.enqueue(reinterpret_cast<const std::uint8_t *>(value.data()), value.size(), 7, 10));
    auto first = send(e, request(Kind::Poll));
    auto again = send(e, request(Kind::Poll));
    assert(wire(first.frame) == wire(again.frame)); assert(e.queued() == 1);
    auto early = request(Kind::Ack, first.frame.sequence, 0); assert(!send(e, early).emit);
    assert(!send(e, request(Kind::Poll, 999)).emit);
    assert(!send(e, request(Kind::Poll, first.frame.sequence, 255)).emit);
    std::uint16_t sequence{}; auto data = record(e, sequence);
    assert(std::string(data.begin() + 6, data.end()) == value);
    assert(data[2] == 7 && data[3] == 0 && data[4] == 0 && data[5] == 0);
    Frame good_ack = ack(sequence, data), bad_ack = good_ack; bad_ack.payload[0] ^= 1;
    assert(!send(e, bad_ack).emit && e.queued() == 1);
    assert(send(e, good_ack).frame.kind == Kind::Acked && e.queued() == 0);
    assert(send(e, good_ack).frame.kind == Kind::Acked && e.queued() == 0); // Lost ACK response.
    assert(send(e, request(Kind::Poll)).frame.kind == Kind::Empty);
    std::array<std::uint8_t, kMaxOpaque> maximum{};
    for (std::size_t i = 0; i < kQueueRecords; ++i) assert(e.enqueue(maximum.data(), maximum.size(), 0, 10));
    assert(!e.enqueue(maximum.data(), maximum.size(), 0, 10));
    assert(e.counters().overflow == 1 && e.queued() == 16);
    auto largest = record(e, sequence); assert(largest.size() == 246);
    assert(send(e, ack(sequence, largest)).emit && e.queued() == 15);
    assert(!send(e, good_ack).emit && e.queued() == 15); // An older ACK cannot consume the next record.
}
static void commands_tests() {
    Engine e; open(e); auto frames = command(1, "#HELLO*00\n");
    std::array<std::uint8_t, kMaxOpaque> output{}; std::size_t size = 123;
    assert(!e.take_command(output.data(), output.size(), size) && size == 0);
    assert(!send(e, frames[1]).emit); // Out-of-order first fragment.
    assert(send(e, frames[0]).frame.kind == Kind::CommandAck);
    assert(send(e, frames[0]).frame.kind == Kind::CommandAck); // Duplicate does not append.
    auto changed = frames[0]; changed.payload[0]++; assert(!send(e, changed).emit);
    assert(!e.take_command(output.data(), output.size(), size));
    for (std::size_t i = 1; i < frames.size(); ++i) {
        auto result = send(e, frames[i]); assert(result.emit);
        assert(result.frame.kind == (i + 1 == frames.size() ? Kind::CommandAccepted : Kind::CommandAck));
    }
    assert(!e.take_command(output.data(), 1, size)); // Small destination retains ready command.
    assert(e.take_command(output.data(), output.size(), size));
    assert(std::string(output.begin(), output.begin() + size) == "#HELLO*00\n");
    assert(!e.take_command(output.data(), output.size(), size));
    assert(send(e, frames.back()).frame.kind == Kind::CommandAccepted);
    assert(!e.take_command(output.data(), output.size(), size)); // Exactly-once handoff.
    auto second = command(2, std::string(240, 'Q'));
    for (const auto &frame : second) assert(send(e, frame).emit);
    assert(e.take_command(output.data(), output.size(), size) && size == 240);
    assert(!send(e, frames[0]).emit); // Previous command cannot be executed again.
    auto corrupt = command(3, "#STATUS*00\n"); corrupt[0].payload[2] ^= 1;
    for (std::size_t i = 0; i + 1 < corrupt.size(); ++i) assert(send(e, corrupt[i]).emit);
    assert(!send(e, corrupt.back()).emit);
    assert(!e.take_command(output.data(), output.size(), size));
    Engine partial; open(partial); assert(send(partial, frames[0]).emit);
    assert(partial.tick(30010).release_tx);
    assert(!partial.take_command(output.data(), output.size(), size));
    assert(partial.counters().commands_abandoned == 1);
}
static void shim_tests() {
    qm_sp_init(); auto hello = wire(request(Kind::Open)); qm_sp_result result{};
    for (char c : hello) result = qm_sp_feed(c, 0);
    assert(result.emit && result.length == 24 && qm_sp_active());
    assert(qm_sp_enqueue(reinterpret_cast<const std::uint8_t *>("test"), 4, 2, 2));
    assert(qm_sp_queued() == 1 && qm_sp_overflow() == 0);
    assert(qm_sp_abort().release_tx && !qm_sp_active());
    qm_sp_init();
    result = qm_sp_receive(hello.data(), hello.size(), 0); assert(result.emit);
    for (std::size_t i = 0; i < 12; ++i) assert(!qm_sp_feed(hello[i], 1).emit);
    assert(qm_sp_tick(30000).release_tx);
    auto fresh = request(Kind::Open); fresh.session++;
    for (char c : wire(fresh)) result = qm_sp_feed(c, 30001);
    assert(result.emit && qm_sp_active()); // Old partial frame was discarded.
}
static void reserved_control_tests() {
    Engine e; open(e);
    const auto *observation = reinterpret_cast<const std::uint8_t *>("@W,test\n");
    for (unsigned i = 0; i < 12; ++i) assert(e.enqueue(observation, 8, 0, 10, 4));
    for (unsigned i = 0; i < 1000; ++i) assert(!e.enqueue(observation, 8, 0, 10, 4));
    assert(e.counters().overflow == 1000 && e.queued() == 12);
    // Observation saturation cannot consume HELLO's three records or STOP ACK.
    for (const char *control : {"@A,HELLO\n", "@I,identity\n", "@H,hello\n", "@A,STOP\n"}) {
        assert(e.enqueue(reinterpret_cast<const std::uint8_t *>(control), std::strlen(control), 0, 10));
    }
    assert(e.queued() == 16);
    std::uint16_t sequence = 0;
    for (unsigned i = 0; i < 16; ++i) {
        auto data = record(e, sequence);
        assert(sequence == i + 1 && send(e, ack(sequence, data)).emit);
    }
    assert(e.queued() == 0);
    // Envelope serialization age is independent of fresh mutex-protected time.
    assert(send(e, request(Kind::Clock), 100).emit);
    assert(e.enqueue(observation, 8, 10, 100, 4));
}
static void malformed_input_tests() {
    Engine e; open(e); Receiver receiver; std::array<char, kWireBytes> complete{};
    std::mt19937 random(0x5c017);
    for (unsigned i = 0; i < 200000; ++i) {
        char c = static_cast<char>(random() & 255);
        if (receiver.byte(c, complete)) {
            auto r = e.receive(complete.data(), complete.size(), 15);
            assert(!r.emit);
        }
    }
    for (unsigned i = 0; i < 10000; ++i) {
        Frame bad = request(static_cast<Kind>(1 + random() % 15), random() & 65535, random() & 255);
        bad.session = SESSION + 1; // Valid CRC with another session is always silent.
        if (bad.kind == Kind::Open) bad.sequence = 1;
        assert(!send(e, bad, 20).emit);
    }
}
int main() {
    codec_tests(); lifecycle_tests(); records_tests(); commands_tests(); shim_tests(); reserved_control_tests(); malformed_input_tests();
    std::cout << "portable transport checks passed\n";
}
