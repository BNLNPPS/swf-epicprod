#pragma once
// Restart npsim's own event seeder for a new request of a resident simulation.
//
// The seeder (DD4hep DDG4/plugins/Geant4EventSeed, on with
// --random.enableEventSeed) keeps the first job seed it sees for the life of
// the process. A particle-gun request is a job of its own, with its own seed,
// so the seeder must take the request's. DD4hep does not install the class's
// header: its declaration is repeated here for its members only, and
// restart() refuses a seeder whose members do not hold what they should.
#include <DDG4/Geant4RunAction.h>
#include <stdexcept>
#include <string>

class G4Event;
namespace dd4hep { namespace sim {
class Geant4EventSeed : public Geant4RunAction {
protected:
  unsigned int m_initialSeed;
  unsigned int m_runID;
  std::string m_type;
  bool m_initialised;
public:
  Geant4EventSeed(Geant4Context*, const std::string&);
  virtual ~Geant4EventSeed();
  void begin(const G4Run*);
  void beginEvent(const G4Event*);
};
}}

namespace epicprod {
struct SeederMembers : public dd4hep::sim::Geant4EventSeed {
  static dd4hep::sim::Geant4EventSeed* of(dd4hep::sim::Geant4Action* action) {
    auto* seeder = static_cast<dd4hep::sim::Geant4EventSeed*>(action);
    if (!action || action->name().rfind("EventSeeder", 0) != 0 || seeder->*(&SeederMembers::m_type) != action->name())
      throw std::runtime_error("npsim's event seeder is not the class this payload knows");
    return seeder;
  }
  static void restart(dd4hep::sim::Geant4EventSeed* seeder) { seeder->*(&SeederMembers::m_initialised) = false; }
  static unsigned int seed(dd4hep::sim::Geant4EventSeed* seeder) {
    return seeder->*(&SeederMembers::m_initialised) ? seeder->*(&SeederMembers::m_initialSeed) : 0;
  }
};
inline void restartSeeder(dd4hep::sim::Geant4Action* action) {
  SeederMembers::restart(SeederMembers::of(action));
}
inline unsigned int seederSeed(dd4hep::sim::Geant4Action* action) {
  return SeederMembers::seed(SeederMembers::of(action));
}
}
