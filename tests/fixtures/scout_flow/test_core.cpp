#include "compact.hpp"
#include "wire.hpp"
#include "engine.hpp"
#include "scout_poll_v2.h"
#include <array>
#include <cassert>
#include <cstdio>
#include <cstring>

static void reset_metadata() {
    const std::uint8_t reasons[]={0,1,3,4,6,7,8,9,255};
    scout_v2::Engine engine;
    scout_v2::Frame request; request.kind=scout_v2::Open; request.session=1000;
    std::array<std::uint8_t,scout_v2::kRequestBytes> wire{};
    auto check=[](const scout_v2::Frame &frame,std::uint8_t reason) {
        assert(frame.kind==scout_v2::Opened && frame.payload[9]==reason && frame.payload[10]==1);
        for(std::size_t i=11;i<frame.payload.size();++i) assert(!frame.payload[i]);
    };
    assert(scout_v2::encode_request(request,wire));
    auto reply=engine.receive(wire.data(),wire.size(),100);
    assert(reply.emit); check(reply.frame,0); // A portable host model has no MCU reset reason.
    assert(engine.abort().release_tx);
    for(auto reason:reasons) {
        engine.set_reset_reason(reason);
        ++request.session; assert(scout_v2::encode_request(request,wire));
        reply=engine.receive(wire.data(),wire.size(),200);
        assert(reply.emit); check(reply.frame,reason);
        assert(engine.abort().release_tx);
        ++request.session; assert(scout_v2::encode_request(request,wire));
        reply=engine.receive(wire.data(),wire.size(),300);
        assert(reply.emit); check(reply.frame,reason); // A new lease is not a reboot.
        assert(engine.abort().release_tx);

        auto initialized=qm_sp2_init(); assert(!initialized.emit);
        qm_sp2_set_reset_reason(reason);
        ++request.session; assert(scout_v2::encode_request(request,wire));
        qm_sp2_result result{};
        for(std::size_t i=0;i<wire.size();++i) {
            result=qm_sp2_feed(wire[i],400);
            assert(result.emit==(i==wire.size()-1));
        }
        scout_v2::Frame decoded;
        assert(result.length==31 && scout_v2::decode_reply(result.frame,result.length,decoded));
        check(decoded,reason);
        auto stopped=qm_sp2_init(); assert(!stopped.emit && stopped.release_tx);
        ++request.session; assert(scout_v2::encode_request(request,wire));
        for(auto byte:wire) result=qm_sp2_feed(byte,500);
        assert(result.emit && scout_v2::decode_reply(result.frame,result.length,decoded));
        check(decoded,reason); // ABI init must preserve boot diagnostics, like generation.
        assert(qm_sp2_abort().release_tx);
    }
}

int main() {
    reset_metadata();
    const std::uint8_t sample[]="@L,1,test*5B\n";
    std::array<std::uint8_t,512> out{},back{};
    // Fuzz bounded malformed inputs through both codecs and core under sanitizers.
    std::uint32_t random=0x65023200;
    auto next=[&random](){random^=random<<13;random^=random>>17;random^=random<<5;return random;};
    scout_v2::Engine engine;
    for(unsigned test=0;test<30000;++test) {
        std::array<std::uint8_t,300> input{};
        for(auto &byte:input) byte=static_cast<std::uint8_t>(next());
        std::size_t n=next()%input.size(),encoded=0,restored=0;
        if(scout_v2::pack(input.data(),n,out.data(),out.size(),encoded)) {
            assert(scout_v2::unpack(out.data(),encoded,back.data(),back.size(),restored));
            assert(restored==n && !std::memcmp(input.data(),back.data(),n));
        }
        scout_v2::unpack(input.data(),n,out.data(),out.size(),restored);
        scout_v2::Frame frame;
        scout_v2::decode_request(input.data(),n,frame);
        scout_v2::decode_reply(input.data(),n,frame);
        auto result=engine.receive(input.data(),n,test);
        assert(!result.emit);
    }
    scout_v2::Frame request; request.kind=scout_v2::Open; request.session=123;
    std::array<std::uint8_t,scout_v2::kRequestBytes> wire{};
    assert(scout_v2::encode_request(request,wire));
    assert(engine.receive(wire.data(),wire.size(),100000).emit);
    assert(engine.capacity(scout_v2::Priority::Data)==12);
    // Invalid native input must never bypass the compact/fallback integrity check.
    assert(engine.enqueue(sample,sizeof(sample)-1,100000,100000,scout_v2::Priority::Data,engine.generation())==scout_v2::Accepted::Invalid);
    assert(engine.abort().release_tx);
    assert(engine.capacity(scout_v2::Priority::Data)==0);
    std::puts("Native bounded codec/core sanitizer checks passed (30000 malformed cases).");
}
