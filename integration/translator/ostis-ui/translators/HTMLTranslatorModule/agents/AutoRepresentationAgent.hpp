/*
 * This source file is part of an OSTIS project. For the latest info, see http://ostis.net
 * Distributed under the MIT License
 * (See accompanying file COPYING.MIT or copy at http://opensource.org/licenses/MIT)
 */

#pragma once

#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <tuple>
#include <vector>

#include <sc-memory/sc_agent.hpp>
#include <sc-memory/sc_event_subscription.hpp>

namespace htmlTranslationModule
{

// Coalesces changes of the active interface and initiates one translation after
// a short quiet period. Dynamic subscriptions are limited to that interface.
class AutoRepresentationController
{
public:
  static AutoRepresentationController & Instance();

  void Start();
  void Stop();
  void RequestRefresh();

private:
  using Clock = std::chrono::steady_clock;
  using Subscriptions = std::vector<std::shared_ptr<ScEventSubscription>>;

  AutoRepresentationController() = default;

  void Run(std::stop_token const & stopToken);
  void RequestTranslation(ScAddr const & interfaceNode, ScAddr const & connector);
  void RefreshSubscriptions();
  ScAddr GetActiveInterface();
  void Translate(ScAddr const & interfaceNode);

  template <class TScEvent>
  void Subscribe(ScAddr const & element, ScAddr const & interfaceNode)
  {
    auto subscription = m_context.CreateElementaryEventSubscription<TScEvent>(
        element,
        [this, interfaceNode](TScEvent const & event)
        {
          RequestTranslation(interfaceNode, std::get<1>(event.GetTriple()));
        });
    m_subscriptions.push_back(std::move(subscription));
  }

  void SubscribeNode(ScAddr const & element, ScAddr const & interfaceNode);
  void SubscribeValueLinks(ScAddr const & owner, ScAddr const & interfaceNode);

  ScAgentContext m_context;
  std::jthread m_worker;
  std::condition_variable m_condition;
  std::mutex m_mutex;
  Subscriptions m_subscriptions;
  std::vector<ScAddr> m_deferredConnectors;
  ScAddr m_interface;
  Clock::time_point m_lastChange;
  bool m_dirty = false;
  bool m_translating = false;
  bool m_running = false;
};

class AutoRepresentationAgent final
    : public ScAgent<ScEventAfterGenerateOutgoingArc<ScType::ConstPermPosArc>>
{
public:
  ScAddr GetEventSubscriptionElement() const override;
  ScAddr GetActionClass() const override;

  ScResult DoProgram(
      ScEventAfterGenerateOutgoingArc<ScType::ConstPermPosArc> const & event,
      ScAction & action) override;
};

class AutoRepresentationResetAgent final
    : public ScAgent<ScEventBeforeEraseOutgoingArc<ScType::ConstPermPosArc>>
{
public:
  ScAddr GetEventSubscriptionElement() const override;
  ScAddr GetActionClass() const override;

  ScResult DoProgram(
      ScEventBeforeEraseOutgoingArc<ScType::ConstPermPosArc> const & event,
      ScAction & action) override;
};

}  // namespace htmlTranslationModule
