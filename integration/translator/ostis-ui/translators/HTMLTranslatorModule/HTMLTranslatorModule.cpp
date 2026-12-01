/*
 * This source file is part of an OSTIS project. For the latest info, see http://ostis.net
 * Distributed under the MIT License
 * (See accompanying file COPYING.MIT or copy at http://opensource.org/licenses/MIT)
 */

#include "agents/AutoRepresentationAgent.hpp"
#include "agents/HTMLTranslatorAgent.hpp"
#include "keynodes/HTMLTranslatorKeynodes.hpp"

#include "HTMLTranslatorModule.hpp"

using namespace htmlTranslationModule;

void HTMLTranslatorModule::Initialize(ScMemoryContext *)
{
  AutoRepresentationController::Instance().Start();
}

void HTMLTranslatorModule::Shutdown(ScMemoryContext *)
{
  AutoRepresentationController::Instance().Stop();
}

SC_MODULE_REGISTER(HTMLTranslatorModule)
    ->Agent<HTMLTranslatorAgent>()
    ->Agent<AutoRepresentationAgent>()
    ->Agent<AutoRepresentationResetAgent>();
