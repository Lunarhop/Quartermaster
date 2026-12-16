#include "compact.hpp"
#include "wire.hpp"
#include "engine.hpp"
#include <array>
#include <cassert>
#include <cstdio>
#include <cstring>

int main() {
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
